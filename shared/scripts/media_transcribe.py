#!/usr/bin/env python3
"""
Usage: media_transcribe.py <url-or-file> [--timestamps] [--model MODEL]
                                         [--language CODE] [--out-dir DIR]
                                         [--chunk-minutes N] [--keep-audio] [--json]

Description: Download a video from a link (Instagram, YouTube, …) — or take a
local media file — and transcribe its audio with OpenAI.

The download step picks the tool that actually works for the host:

  Instagram  → instaloader, by shortcode. yt-dlp hits the login wall on
               instagram.com even for public reels; instaloader fetches a
               public post anonymously, no cookies and no account needed.
  everything → yt-dlp.
  else

Examples:
  media_transcribe.py "https://www.instagram.com/reel/DfqTuHdxfLR/"
  media_transcribe.py "https://youtu.be/KE6qgEZi4yU" --timestamps
  media_transcribe.py ~/clips/interview.mp4 --language pt --timestamps

Models (--model, default gpt-transcribe):
  gpt-transcribe  Best text: real punctuation and casing, no dropped words.
                  Cannot return timestamps.
  whisper-1       The only one that returns segment timestamps, so
                  --timestamps selects it. Noticeably rougher text: lowercase
                  run-on prose that sometimes clips the first word.

Notes:
  - Downloads land in their own fresh directory (default under /tmp), never in
    context/ — context-sync interferes with files written there.
  - Audio longer than --chunk-minutes (default 20) is split and transcribed in
    parts, with timestamps offset back to the original timeline.
  - Needs OPENAI_API_KEY. Run through context/scripts/run.sh, which exports
    context/.env.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import requests

PROJECT_ROOT = Path(__file__).resolve().parents[2]  # shared/scripts/ → repo root
VENV_BIN = PROJECT_ROOT / ".venv" / "bin"

TRANSCRIPTIONS_URL = "https://api.openai.com/v1/audio/transcriptions"
DEFAULT_MODEL = "gpt-transcribe"      # matches BATCH_DEFAULT_MODEL in backend/transcription
TIMESTAMP_MODEL = "whisper-1"         # the only batch model with segment timestamps
REQUEST_TIMEOUT_S = 600

INSTAGRAM_RE = re.compile(r"instagram\.com/(?:[^/]+/)?(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)")


def fail(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    raise SystemExit(1)


def tool(name: str) -> str:
    """Prefer the project venv's copy of a CLI, fall back to PATH."""
    local = VENV_BIN / name
    if local.is_file():
        return str(local)
    found = shutil.which(name)
    if not found:
        fail(f"{name} not found. Install it with: .venv/bin/pip install {name}")
    return found


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def api_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if key:
        return key
    env = PROJECT_ROOT / "context" / ".env"          # direct invocation, no run.sh
    if env.is_file():
        for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("OPENAI_API_KEY="):
                return line.split("=", 1)[1].strip().strip("'\"")
    fail("OPENAI_API_KEY is not set (run via context/scripts/run.sh)")
    return ""


# ---------------------------------------------------------------- downloading

def download_instagram(shortcode: str, out_dir: Path) -> tuple[Path, dict]:
    """Fetch a public Instagram post anonymously. Returns (video, metadata)."""
    dest = out_dir / "instaloader"
    proc = run([
        tool("instaloader"),
        "--no-profile-pic", "--no-captions", "--no-compress-json",
        f"--dirname-pattern={dest}", "--", f"-{shortcode}",
    ])
    videos = sorted(dest.glob("*.mp4"))
    if not videos:
        detail = (proc.stderr or proc.stdout or "").strip()[-500:]
        fail(f"instaloader downloaded no video for {shortcode}. {detail}")

    meta: dict = {}
    for path in sorted(dest.glob("*.json")):
        try:
            node = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        node = node.get("node", node)
        caption = ""
        try:
            caption = node["edge_media_to_caption"]["edges"][0]["node"]["text"]
        except (KeyError, IndexError, TypeError):
            caption = str(node.get("caption") or "")
        meta = {
            "owner": (node.get("owner") or {}).get("username", ""),
            "caption": caption,
            "taken_at": node.get("taken_at_timestamp"),
        }
        break
    return videos[0], meta


def download_yt_dlp(url: str, out_dir: Path) -> tuple[Path, dict]:
    proc = run([
        tool("yt-dlp"), "--no-warnings", "-f", "bv*+ba/b",
        "-o", str(out_dir / "source.%(ext)s"), "--write-info-json", url,
    ])
    media = [p for p in sorted(out_dir.glob("source.*")) if p.suffix != ".json"]
    if not media:
        detail = (proc.stderr or proc.stdout or "").strip()[-500:]
        fail(f"yt-dlp downloaded nothing from {url}. {detail}")

    meta: dict = {}
    info = out_dir / "source.info.json"
    if info.is_file():
        try:
            node = json.loads(info.read_text(encoding="utf-8"))
            meta = {
                "owner": node.get("uploader") or node.get("channel") or "",
                "caption": node.get("title") or "",
                "taken_at": node.get("timestamp"),
            }
        except ValueError:
            pass
    return media[0], meta


def fetch_source(source: str, out_dir: Path) -> tuple[Path, dict]:
    local = Path(source).expanduser()
    if local.is_file():
        return local, {}
    if not source.lower().startswith(("http://", "https://")):
        fail(f"not a file and not a URL: {source}")

    match = INSTAGRAM_RE.search(source)
    if match:
        return download_instagram(match.group(1), out_dir)
    return download_yt_dlp(source, out_dir)


# ------------------------------------------------------------------- audio

def duration_s(path: Path) -> float:
    proc = run([
        tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
        "-of", "csv=p=0", str(path),
    ])
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return 0.0


def extract_audio(media: Path, out_dir: Path) -> Path:
    """Mono 16 kHz 64 kbps mp3 — what the transcription models want, and small
    enough that ~50 min still fits the API's 25 MB upload ceiling."""
    audio = out_dir / "audio.mp3"
    proc = run([
        tool("ffmpeg"), "-y", "-v", "error", "-i", str(media),
        "-vn", "-ac", "1", "-ar", "16000", "-b:a", "64k", str(audio),
    ])
    if not audio.is_file():
        fail(f"ffmpeg could not extract audio: {proc.stderr.strip()[-500:]}")
    return audio


def split_audio(audio: Path, chunk_s: int, total_s: float, out_dir: Path) -> list[tuple[Path, float]]:
    """Cut into (chunk, offset) pairs. Accurate seek: -ss after -i."""
    if total_s <= chunk_s:
        return [(audio, 0.0)]
    parts: list[tuple[Path, float]] = []
    start = 0.0
    while start < total_s:
        part = out_dir / f"chunk_{int(start):06d}.mp3"
        run([
            tool("ffmpeg"), "-y", "-v", "error", "-i", str(audio),
            "-ss", str(start), "-t", str(chunk_s),
            "-ac", "1", "-ar", "16000", "-b:a", "64k", str(part),
        ])
        if part.is_file() and part.stat().st_size > 0:
            parts.append((part, start))
        start += chunk_s
    return parts


# -------------------------------------------------------------- transcribing

def transcribe_part(path: Path, model: str, language: str, key: str, want_segments: bool) -> dict:
    data = {"model": model, "response_format": "verbose_json" if want_segments else "json"}
    if language:
        data["language"] = language
    if want_segments:
        data["timestamp_granularities[]"] = "segment"

    with path.open("rb") as fh:
        resp = requests.post(
            TRANSCRIPTIONS_URL,
            headers={"Authorization": f"Bearer {key}"},
            data=data,
            files={"file": (path.name, fh, "audio/mpeg")},
            timeout=REQUEST_TIMEOUT_S,
        )
    if resp.status_code != 200:
        fail(f"transcription failed ({resp.status_code}): {resp.text[:400]}")
    return resp.json()


def transcribe(parts: list[tuple[Path, float]], model: str, language: str,
               key: str, want_segments: bool) -> tuple[str, list[dict]]:
    texts: list[str] = []
    segments: list[dict] = []
    for path, offset in parts:
        body = transcribe_part(path, model, language, key, want_segments)
        texts.append((body.get("text") or "").strip())
        for seg in body.get("segments") or []:
            segments.append({
                "start": float(seg.get("start", 0.0)) + offset,
                "end": float(seg.get("end", 0.0)) + offset,
                "text": (seg.get("text") or "").strip(),
            })
    return "\n\n".join(t for t in texts if t), segments


def stamp(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60}:{total % 60:02d}"


def main() -> int:
    ap = argparse.ArgumentParser(add_help=True, description="Download a video and transcribe it.")
    ap.add_argument("source", help="URL (Instagram, YouTube, …) or a local media file")
    ap.add_argument("--timestamps", action="store_true",
                    help=f"segment timestamps; forces --model {TIMESTAMP_MODEL}")
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--language", default="", help="ISO code hint; default auto-detect")
    ap.add_argument("--out-dir", default="", help="download directory (default: a fresh /tmp dir)")
    ap.add_argument("--chunk-minutes", type=int, default=20)
    ap.add_argument("--keep-audio", action="store_true", help="keep the extracted mp3 and chunks")
    ap.add_argument("--json", action="store_true", dest="as_json")
    args = ap.parse_args()

    model = TIMESTAMP_MODEL if args.timestamps else args.model
    if args.timestamps and args.model != DEFAULT_MODEL and args.model != TIMESTAMP_MODEL:
        fail(f"--timestamps needs {TIMESTAMP_MODEL}; {args.model} cannot return them")

    key = api_key()
    out_dir = Path(args.out_dir).expanduser() if args.out_dir else Path(
        tempfile.mkdtemp(prefix="media-transcribe-"))
    out_dir.mkdir(parents=True, exist_ok=True)

    media, meta = fetch_source(args.source, out_dir)
    audio = extract_audio(media, out_dir)
    total = duration_s(audio)
    parts = split_audio(audio, args.chunk_minutes * 60, total, out_dir)
    text, segments = transcribe(parts, model, args.language, key, args.timestamps)

    lines = [f"[{stamp(s['start'])}] {s['text']}" for s in segments] if segments else [text]
    transcript = "\n".join(lines)
    (out_dir / "transcript.txt").write_text(transcript + "\n", encoding="utf-8")

    result = {
        "source": args.source,
        "media": str(media),
        "duration_s": round(total, 2),
        "model": model,
        "metadata": meta,
        "text": text,
        "segments": segments,
        "out_dir": str(out_dir),
    }
    (out_dir / "transcript.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    if not args.keep_audio:
        for path, _ in parts:
            if path != audio:
                path.unlink(missing_ok=True)

    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if meta.get("owner") or meta.get("caption"):
            print(f"{meta.get('owner', '')} — {meta.get('caption', '')}".strip(" —"))
        print(f"{stamp(total)} · {model} · {out_dir}\n")
        print(transcript)
    return 0


if __name__ == "__main__":
    sys.exit(main())

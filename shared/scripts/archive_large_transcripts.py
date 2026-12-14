#!/usr/bin/env python3
"""Usage: archive_large_transcripts.py [--apply] [--limit-mib N]
Description: Keep oversized conversation transcripts recoverable from git.

GitHub rejects any single file over 100 MiB — and it rejects the *whole push*,
so one oversized blob blocks every future backup of `context/`. A few of
Rodrigo's conversations cross that line because roughly 45% of their bytes are
base64 screenshots inside tool results (avatar renders, tarot art, UI shots).

Rather than mutate a live transcript (the app, session resume, the history
index and `/api/sessions/<id>/tool-images/...` all read these files in place),
this writes a **compressed snapshot** next to it:

    context/<id>.jsonl   ->   context/archive/<id>.jsonl.zst

zstd gets ~3.1x on this content where gzip manages only ~1.5x, because the
base64 payloads are already-compressed images and zstd's larger window still
finds repetition across them. 125 MB -> 40 MB, comfortably under the limit.
Restore with:  zstd -d context/archive/<id>.jsonl.zst -o <id>.jsonl

The oversized original must also be listed in context/.gitignore; this script
reports any that are not. It never deletes or edits a transcript.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

CONTEXT = Path(__file__).resolve().parent.parent.parent / "context"
ARCHIVE = CONTEXT / "archive"
MIB = 1024 * 1024
GITHUB_LIMIT_MIB = 100
WARN_MIB = 90
ZSTD_LEVEL = "10"


def ignored(rel: str) -> bool:
    return subprocess.run(
        ["git", "check-ignore", "-q", rel], cwd=CONTEXT, capture_output=True
    ).returncode == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write archives (default: dry run)")
    ap.add_argument("--limit-mib", type=int, default=GITHUB_LIMIT_MIB)
    args = ap.parse_args()

    oversized, warn, wrote, fresh, needs_ignore = [], [], [], [], []

    for src in sorted(CONTEXT.glob("*.jsonl")):
        mib = src.stat().st_size / MIB
        if mib >= args.limit_mib:
            oversized.append((src, mib))
        elif mib >= WARN_MIB:
            warn.append((src.name, mib))

    if oversized and args.apply:
        ARCHIVE.mkdir(exist_ok=True)

    for src, mib in oversized:
        if not ignored(src.name):
            needs_ignore.append(src.name)
        dst = ARCHIVE / (src.name + ".zst")
        if dst.exists() and dst.stat().st_mtime >= src.stat().st_mtime:
            fresh.append((src.name, dst.stat().st_size / MIB))
            continue
        if not args.apply:
            wrote.append((src.name, mib, None))
            continue
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        subprocess.run(
            ["zstd", "-" + ZSTD_LEVEL, "-q", "-f", "-o", str(tmp), str(src)], check=True
        )
        # Verify before publishing: a corrupt archive of a file git will never
        # hold is worse than no archive.
        subprocess.run(["zstd", "-t", "-q", str(tmp)], check=True)
        tmp.replace(dst)
        wrote.append((src.name, mib, dst.stat().st_size / MIB))

    print("DRY RUN (pass --apply to write)" if not args.apply else "APPLIED")
    for name, mib, out in wrote:
        if out is None:
            print(f"  would archive  {name}  ({mib:.0f} MiB)")
        else:
            print(f"  archived       {name}  {mib:.0f} -> {out:.0f} MiB")
    for name, out in fresh:
        print(f"  already current{name}  ({out:.0f} MiB archive)")
    for name, mib in warn:
        print(f"  ! approaching the {args.limit_mib} MiB limit: {name} ({mib:.0f} MiB)")
    if needs_ignore:
        print("\n  These are over the limit but NOT gitignored — the next push will be")
        print("  rejected outright. Add to context/.gitignore:")
        for name in needs_ignore:
            print(f"    /{name}")
    if not oversized and not warn:
        print("  nothing oversized")
    return 0


if __name__ == "__main__":
    sys.exit(main())

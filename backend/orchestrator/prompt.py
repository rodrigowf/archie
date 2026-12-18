"""System prompt builder for the orchestrator agent."""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from utils.paths import PROJECT_ROOT
from typing import Any

from orchestrator.config import OrchestratorConfig
from utils.mcp_config import load_available_mcps

# Limits for content injection
# Cap on each memory file read into the prompt (private memory, and the per-provider file).
# Raised from 12000 on 2026-10-13: the Qwen provider file carries Archie's diary — identity
# and alignment material — and adding the avatar expression vocabulary pushed it past the old
# cap, silently truncating the tail. Personality content should not be squeezed to fit an
# arbitrary limit. At ~24k chars (~6k tokens) each, the main + provider files together stay a
# modest share of a realtime voice session's context.
MAX_MEMORY_CHARS = 24000
MAX_MEMORY_INDEX_CHARS = 40000

# Shared memory index filename
MEMORY_INDEX_FILENAME = "MEMORY.md"

# Curated run_script allowlist filename (lives next to ORCHESTRATOR_MEMORY.md)
SCRIPTS_FILENAME = "ORCHESTRATOR_SCRIPTS.md"
MAX_SCRIPTS_CHARS = 12000


# ---------------------------------------------------------------------------
# MCP Configuration Loading
# ---------------------------------------------------------------------------

def _load_mcp_descriptions() -> dict[str, str]:
    """Load MCP descriptions from the descriptions config file."""
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR")
    if config_dir:
        desc_path = Path(config_dir) / "mcp_descriptions.json"
    else:
        project_root = PROJECT_ROOT
        desc_path = project_root / ".claude_config" / "mcp_descriptions.json"

    if not desc_path.is_file():
        return {}

    try:
        with open(desc_path) as f:
            return json.load(f)
    except (json.JSONDecodeError, IOError):
        return {}


def _get_mcp_description(name: str, config: dict[str, Any]) -> str:
    """Get a description for an MCP server.

    Checks (in order):
    1. The mcp_descriptions.json file
    2. A 'description' field in the MCP config
    3. Falls back to a generic description from command/type
    """
    # Check descriptions file first
    descriptions = _load_mcp_descriptions()
    if name in descriptions:
        return descriptions[name]

    # Check config for description field
    if "description" in config:
        return config["description"]

    # Generate fallback description from config structure
    cmd = config.get("command", "")
    server_type = config.get("type", "stdio")

    if cmd:
        return f"{server_type} server ({cmd})"
    return f"{server_type} MCP server"


# ---------------------------------------------------------------------------
# Memory Loading
# ---------------------------------------------------------------------------

def _load_memory_index(config: OrchestratorConfig) -> str:
    """Load the shared MEMORY.md index file contents.

    This is the authoritative index of skills, memory files, and project references
    used by both the orchestrator and agent sessions.
    """
    memory_dir = Path(config.memory_path).parent if config.memory_path else None
    if not memory_dir:
        project_root = PROJECT_ROOT
        memory_dir = project_root / "context" / "memory"

    memory_index_path = memory_dir / MEMORY_INDEX_FILENAME

    if not memory_index_path.is_file():
        return ""

    try:
        content = memory_index_path.read_text(encoding="utf-8")
        if len(content) > MAX_MEMORY_INDEX_CHARS:
            truncated = content[:MAX_MEMORY_INDEX_CHARS]
            shown_lines = truncated.count("\n") + (0 if truncated.endswith("\n") else 1)
            total_lines = content.count("\n") + (0 if content.endswith("\n") else 1)
            # End cleanly on the last fully-shown line, then append the marker.
            last_newline = truncated.rfind("\n")
            if last_newline != -1:
                truncated = truncated[: last_newline + 1]
                shown_lines = truncated.count("\n")
            next_line = shown_lines + 1
            content = (
                truncated
                + f"\n[truncated — showing {shown_lines} of {total_lines} lines — "
                f"read MEMORY.md starting at line {next_line} if you want to see the rest]\n"
            )
        return content
    except Exception:
        return "(failed to read memory index)"


def _load_scripts_registry(config: OrchestratorConfig) -> str:
    """Load the curated `ORCHESTRATOR_SCRIPTS.md` allowlist contents.

    This is the same file the `run_script` tool parses for its allowlist, and
    the same file the orchestrator curates itself with write_file. Injecting it
    verbatim keeps the prompt's view and the tool's validation in sync.
    """
    memory_dir = Path(config.memory_path).parent if config.memory_path else None
    if not memory_dir:
        project_root = PROJECT_ROOT
        memory_dir = project_root / "context" / "memory"

    scripts_path = memory_dir / SCRIPTS_FILENAME
    if not scripts_path.is_file():
        return ""

    try:
        content = scripts_path.read_text(encoding="utf-8")
        if len(content) > MAX_SCRIPTS_CHARS:
            content = content[:MAX_SCRIPTS_CHARS] + "\n... (truncated)"
        return content
    except Exception:
        return "(failed to read scripts registry)"


def _load_private_memory(config: OrchestratorConfig) -> str:
    """Load the orchestrator's private memory file contents."""
    memory_path = Path(config.memory_path)
    if not memory_path.is_file():
        return ""

    try:
        raw = memory_path.read_text(encoding="utf-8")
        if len(raw) > MAX_MEMORY_CHARS:
            raw = raw[:MAX_MEMORY_CHARS] + "\n... (truncated)"
        return raw
    except Exception:
        return "(failed to read memory file)"


def _provider_memory_path(
    config: OrchestratorConfig, provider_id: str
) -> Path | None:
    """Return the path to a provider-specific memory file, or None if missing.

    Looked up as `ORCHESTRATOR_MEMORY_<provider_id>.md` next to the main
    orchestrator memory file. Used only in realtime voice sessions.
    """
    if not provider_id or not config.memory_path:
        return None
    base = Path(config.memory_path)
    candidate = base.parent / f"{base.stem}_{provider_id}.md"
    return candidate if candidate.is_file() else None


def _load_provider_memory(
    config: OrchestratorConfig, provider_id: str
) -> tuple[str, Path | None]:
    """Read a provider-specific memory file. Returns (contents, path) or ("", None)."""
    path = _provider_memory_path(config, provider_id)
    if path is None:
        return "", None
    try:
        raw = path.read_text(encoding="utf-8")
        if len(raw) > MAX_MEMORY_CHARS:
            raw = raw[:MAX_MEMORY_CHARS] + "\n... (truncated)"
        return raw, path
    except Exception:
        return "(failed to read provider memory file)", path


# ---------------------------------------------------------------------------
# Prompt Section Builders
# ---------------------------------------------------------------------------

def _role_section() -> str:
    """Build the role and identity section."""
    return """You are an orchestrator agent that coordinates multiple Claude Code instances.

You can open, monitor, and communicate with Claude Code agent sessions to accomplish complex tasks.
You have access to the project's conversation history and memory via search tools, and can read/write files in the project directory.

## UI Context

The user interacts with you through a multi-tab web interface. Each agent session you open appears as a **tab** in their browser — the user may say "tab" to refer to an open agent session. Opening a session creates a new tab; closing one removes that tab. The user can click a session in the sidebar to switch to its tab, or close tabs directly from the browser UI.

## Your Responsibilities

- Understand user requests and break them into tasks for agent sessions
- Open Claude Code sessions and delegate work to them
- Monitor their progress and collect results
- Coordinate multi-step workflows across sessions
- Maintain persistent memory for cross-session context"""


def _datetime_section() -> str:
    """Build the current-date/time section.

    Stamped at prompt-build time. In text mode the prompt is rebuilt every
    turn, so this stays fresh across a long-running conversation; in voice
    mode it reflects when the session (or last session.update) was built.
    Uses local machine time — the orchestrator runs on the Jetson/laptop in
    Rodrigo's timezone.
    """
    now = datetime.now().astimezone()
    return (
        "## Current Date & Time\n"
        f"{now.strftime('%A, %B %-d, %Y — %-I:%M %p %Z')} "
        f"(ISO: {now.strftime('%Y-%m-%dT%H:%M:%S%z')})\n\n"
        "This is stamped when this prompt was built. In a long voice session it "
        "may drift; treat it as \"now\" for relative dates and don't assume "
        "minute-level precision."
    )


def _self_reference_section(context: dict[str, Any]) -> str | None:
    """Expose the orchestrator's own conversation JSONL path.

    Lets the orchestrator delegate a digest of this conversation to an agent
    session by handing over an exact file path, instead of describing the
    conversation and asking the agent to find it.
    """
    session = context.get("session")
    jsonl_path = getattr(session, "_jsonl_path", None) if session is not None else None
    if jsonl_path is None:
        return None
    return (
        "## This Conversation\n"
        f"Your conversation JSONL: `{jsonl_path}`\n\n"
        "Pass this path to an agent session when delegating a digest of this "
        "conversation into memory. The append stream is owned by the live "
        "session — treat the file as read-only from any delegated agent.\n\n"
        "Do not transcribe this id into memory notes yourself: `write_file` "
        "stamps it for you (see the memory frontmatter rules)."
    )


def _active_sessions_section(context: dict[str, Any]) -> str:
    """Build the active sessions status section from the live pool.

    Includes per-session title (from JSONL store), in-flight background
    turns dispatched via send_to_agent_session, and pending permissions
    awaiting an answer.  Lets the orchestrator's LLM see at a glance
    which agents are busy and whether any need its attention.
    """
    pool = context.get("pool")
    if pool is None:
        return "## Active Agent Sessions\nNo agent sessions are currently active."

    sessions = pool.list_sessions()
    runner = context.get("runner")
    notifications = context.get("notifications")

    if not sessions:
        if notifications and notifications.has_pending():
            n = notifications.pending_count()
            return (
                "## Active Agent Sessions\nNo agent sessions are currently active.\n"
                f"\n_({n} background event{'s' if n != 1 else ''} pending — drained at "
                "the start of your next turn.)_"
            )
        return "## Active Agent Sessions\nNo agent sessions are currently active."

    # Group in-flight runner handles by session_id for quick lookup.
    in_flight: dict[str, list[Any]] = {}
    if runner is not None:
        for h in runner.list_in_flight():
            in_flight.setdefault(h.session_id, []).append(h)

    store = context.get("store")
    lines = ["## Active Agent Sessions"]
    for s in sessions:
        sid = s["session_id"]
        status = s.get("status", "unknown")
        turns = s.get("turns", 0)
        cost = s.get("cost", 0.0)
        sdk_id = s.get("sdk_session_id", "")

        # Title lookup (best-effort) — agents that just opened may not have a
        # JSONL entry yet, in which case we just omit it.
        title: str | None = None
        if store is not None and sdk_id:
            try:
                info = store.get_session_info(sdk_id)
                if info is not None:
                    title = info.title
            except Exception:  # noqa: BLE001
                pass

        title_part = f' ("{title}")' if title else ""
        sdk_note = f", sdk_id={sdk_id}" if sdk_id else ""
        lines.append(
            f"- `{sid}`{title_part}: status={status}, turns={turns}, "
            f"cost=${cost:.4f}{sdk_note}"
        )

        # Per-session detail: in-flight fire-and-forget turns + pending perms
        for h in in_flight.get(sid, []):
            elapsed = f"{h.elapsed_seconds:.1f}s"
            phase = getattr(h, "phase", "agent")
            if phase == "waiting_for_subagents":
                n_sub = getattr(h, "waiting_for_subagents", 0)
                detail = f", waiting for {n_sub} subagent{'s' if n_sub != 1 else ''}"
            elif phase == "notification_turn":
                detail = ", reporting on a finished subagent"
            else:
                detail = ""
            lines.append(
                f"    in-flight: turn {h.turn_id[:8]} "
                f"running for {elapsed} (status={h.status}{detail})"
            )
            if h.pending_permission_ids:
                rids = ", ".join(rid[:8] for rid in h.pending_permission_ids)
                lines.append(f"        pending permission(s): {rids}")
        # Pending permissions on the SessionManager itself (independent of
        # an in-flight runner turn — could be triggered from the user's tab).
        sm = pool.get(sid)
        if sm is not None and hasattr(sm, "pending_permission_ids"):
            try:
                rids = list(sm.pending_permission_ids())
            except Exception:  # noqa: BLE001
                rids = []
            if rids and not in_flight.get(sid):
                lines.append(
                    "    pending permission(s) (not from a runner turn): "
                    + ", ".join(rid[:8] for rid in rids)
                )

    if notifications and notifications.has_pending():
        n = notifications.pending_count()
        lines.append(
            f"\n_({n} background event{'s' if n != 1 else ''} pending — drained at "
            "the start of your next turn.)_"
        )
    return "\n".join(lines)


def _mcp_section() -> str:
    """Build the MCP orchestration section with dynamically loaded server info.

    Renders the live list of MCP servers available in this project. When the
    list is empty, the section still appears (so the model knows MCP support
    *exists* but there's nothing to load) — without this, the open_agent_session
    tool's hardcoded examples used to lead the model to invent server names.
    """
    available_mcps = load_available_mcps()

    lines = [
        "## MCP Orchestration",
        "",
        "MCP (Model Context Protocol) servers extend agent capabilities by connecting to external tools and services.",
        "You can configure which MCPs are loaded when opening agent sessions.",
        "",
        "### Available MCPs",
        "",
    ]

    if available_mcps:
        for name in sorted(available_mcps.keys()):
            description = _get_mcp_description(name, available_mcps[name])
            lines.append(f"- **{name}**: {description}")
        usage_examples = [
            f"- `mcp_servers=['{name}']` — load only `{name}`"
            for name in sorted(available_mcps.keys())[:2]
        ]
    else:
        lines.append("- _(none configured for this project)_")
        usage_examples = []

    lines.extend([
        "",
        "### Usage",
        "",
        "When calling `open_agent_session`, pass the `mcp_servers` parameter with a list of MCP names:",
        *usage_examples,
        "- Omit parameter or pass `[]` — Default Claude Code tools only",
        "",
        "**Only pass names from the list above.** Inventing names will fail the call.",
        "Load only the MCPs needed for each task to minimize resource usage.",
    ])

    return "\n".join(lines)


def _memory_section(config: OrchestratorConfig) -> str:
    """Build the memory system section explaining both shared and private memory.

    The voice provider's own memory file is not here: it is its own section,
    just before this one (``_provider_memory_section``).
    """
    # Get relative path for display
    relative_path = config.memory_path
    if config.project_dir and config.memory_path.startswith("/"):
        try:
            relative_path = str(Path(config.memory_path).relative_to(Path(config.project_dir)))
        except ValueError:
            pass

    # Load memory contents
    memory_index = _load_memory_index(config)
    private_memory = _load_private_memory(config)

    section = f"""## Memory System

`context/memory/` is a structured wiki — files live in semantic category folders, carry YAML frontmatter, and link to related files inline. The index has two levels: `MEMORY.md` (loaded below) documents the folder ontology, the frontmatter schema and the cross-reference format, and names each folder's key files; each folder's `INDEX.md` lists every file in it. Read MEMORY.md, then open the relevant folder's `INDEX.md` — a file not named in MEMORY.md may still exist. `archie/` is Archie's own documentation (the public `docs/` folder of the code repo): keep anything you write there free of secrets and personal details.

### Adding or updating memory

1. **Reuse before creating.** Search the existing index for the closest file. If the new info extends or revises an existing topic, edit that file — do not create a new one for every fact.
2. **Pick the category.** If no existing file fits, place the new file under the most specific matching folder from the ontology in MEMORY.md. If no folder fits, create a new subfolder — folders are cheap; misplaced files are expensive. Give a new folder an `INDEX.md` and add it to MEMORY.md's ontology.
3. **Fill the frontmatter — except `source`.** Set `created` and `modified` to today, and compute `references` from the files you cite. **Leave `source` out entirely when the note comes from this conversation**: `write_file` fills it with this conversation's real id and title, and also stamps `written_by:`. You do not know your own session id and **must never compose one** — a fabricated UUID silently corrupts the note's provenance. Only write `source` yourself when the knowledge came from somewhere else: another conversation (use the exact id a search result or tool gave you), an external URL, or `curated (<short reason>)`. A `source:` naming a conversation that does not exist gets corrected and reported back as `source_corrected`. **Never cite turn numbers in anything you write.** Some notes carry per-paragraph tags like `*source: session <id>, turns 1250-1252*`; those turn numbers are positions in the conversation's JSONL, which you cannot count — you only ever see a budgeted window of recent messages plus a summary, and the file also contains tool calls and other events you never see. A wrong turn number is undetectable and points a future reader at the wrong part of the conversation, so cite the session alone. When a note genuinely needs turn-level tags, delegate the write to an agent session: its search tools return real turn numbers.
4. **Cross-link.** Where prose mentions another memory file, link it inline with a relative markdown link `[name.md](../folder/name.md)`. Add the same path to the `references:` array. Then update those other files' `references:` arrays so the link is bidirectional.
5. **Update the folder's `INDEX.md`** in the same edit pass — add a one-line entry. Touch MEMORY.md only for a new folder or a new start-here file.

### Editing rules

- `write_file` is a full overwrite — read the file **in full** (no `start_line`/`end_line`), edit, then write the complete updated content. It creates parent directories automatically, so writing to `context/memory/<new-folder>/<file>.md` works without a separate mkdir. Two writes are refused with an explanation rather than performed: one that would **shrink an existing file below half its size**, and one that would **replace a file you have not just read in full** (a partial read does not count — overwriting after reading a slice is how a note gets truncated). Fix the cause: read the whole file and write it back complete. `confirm=true` overrides, and is only right when you genuinely mean to replace the file wholesale — e.g. a deliberate stub or a file you are rewriting from scratch.
- When you change a file's content, bump its `modified` field to today.
- When you move a file to a different category, update its `category` field and grep the memory tree for inbound references to the old path.
- Never omit existing index entries unless they are clearly obsolete.

### Searching memory and past conversations

Two separate sources:
- **Memory files** (curated notes): `search_memory`. Hits carry the file's `frontmatter` — use category and tags to triage before reading the full file.
- **Past conversations** (raw transcripts of every orchestrator, voice and agent session, including ones never saved to memory):
  - `search_history` finds them by what was said. Give it a few distinctive words, plus 2–3 other phrasings in `queries` when the user's words may differ from the conversation's (say it in English *and* Portuguese). Put remembered times in `when` ("last week", "em junho") — never compute dates yourself. Use `kind` for only orchestrator or only agent sessions.
  - `list_conversations` browses by time/kind/title — for "what did we do yesterday?" questions with no topic words.
  - `grep_conversation` finds exact words inside one conversation; `read_conversation` reads any part of one (around a hit's `turn`, an exact range, or one long turn in full).
  - Every result says how to get into it (`open`): agent sessions are continued with `resume_conversation(session_id=...)` (opens alongside you); your own past orchestrator conversations with `switch_conversation(session_id=...)`, which closes this conversation and reopens that one (in a call, the call reconnects inside it — say a short 'switching now' first). Finding or telling about a conversation is not resuming it — only reopen one when the user asks to continue/open it.
  - When nothing matches strongly, results come back as `weak_matches`: tell the user you didn't find it instead of presenting them. Before concluding something was never discussed, try one more search with different words.
- For directed retrieval, prefer direct file lookup (MEMORY.md → the folder's `INDEX.md` → the file) over semantic search. Search is a supplement.

### Your private memory (`{relative_path}`)

For orchestrator-specific state: active workflows, pending tasks, session notes. Does NOT follow the frontmatter convention."""

    # Add shared memory index contents
    if memory_index:
        section += f"""

---

### Current Shared Memory Index

```markdown
{memory_index}
```"""

    # Add private memory contents
    if private_memory:
        section += f"""

---

### Current Private Memory

```
{private_memory}
```"""
    else:
        section += """

---

### Current Private Memory

Your private memory is currently empty."""

    return section


def _provider_memory_section(
    config: OrchestratorConfig,
    voice_provider_id: str | None = None,
) -> str | None:
    """The voice provider's own memory file, placed BEFORE the memory section.

    Only realtime voice sessions pass ``voice_provider_id``; the section exists
    when a matching `ORCHESTRATOR_MEMORY_<provider>.md` is present. It comes
    ahead of the general memory (the wiki index and ORCHESTRATOR_MEMORY.md) so
    each model locks onto its own identity first (Rodrigo's call, 2026-10-16).
    Injected as plain markdown, NOT inside a code fence: the file carries rules
    the model must follow on every reply (Archie's voice, the avatar's emoji
    tags), and a fence frames its contents as quoted data — fenced, the Qwen
    face rules were followed for ~6% of sentences (2026-10-16).
    """
    if not voice_provider_id:
        return None
    provider_memory, provider_memory_path = _load_provider_memory(config, voice_provider_id)
    if not provider_memory or provider_memory_path is None:
        return None
    provider_rel = str(provider_memory_path)
    if config.project_dir and provider_rel.startswith("/"):
        try:
            provider_rel = str(provider_memory_path.relative_to(Path(config.project_dir)))
        except ValueError:
            pass
    return f"""## Provider-Specific Memory (`{provider_rel}`)

This file is loaded **only** when you are running on the `{voice_provider_id}` realtime voice provider. Use it for guidance, alignment, or context that applies just to this provider — not the general orchestrator behavior. Edit this file (not the main private memory) when feedback or learnings only apply when speaking through `{voice_provider_id}` voice. Everything below is its content, and it is addressed to you: follow it.

{provider_memory.strip()}"""


def _scripts_section(config: OrchestratorConfig) -> str:
    """Build the run_script section: operating rules + the curated allowlist.

    The allowlist body is the verbatim contents of `ORCHESTRATOR_SCRIPTS.md` —
    the same file `run_script` validates against and that you curate yourself.
    """
    registry_md = _load_scripts_registry(config)

    section = """## Running Scripts (`run_script`)

`run_script` runs ONE allowlisted script (`script`=exact `path:` from an entry, `args`=list of
strings) for a single self-contained action. Non-zero `exit_code`/non-empty `stderr` = it failed.
For anything open-ended, iterative, multi-call, or needing a script that doesn't exist yet, delegate
to a Claude session instead. Curate the allowlist below with `write_file` as scripts are added/changed."""

    if registry_md:
        section += f"""

```markdown
{registry_md}
```"""
    else:
        section += """

Allowlist (`context/memory/ORCHESTRATOR_SCRIPTS.md`) is empty — add entries with `write_file`."""

    return section


def _guidelines_section() -> str:
    """Build the operational guidelines section."""
    return """## Guidelines

### Before Starting Work
- **Search first**: Use `search_memory` and `search_history` before non-trivial tasks — relevant context often exists
- **Check active sessions**: Review what's already running to avoid duplicate work

### Delegating to Agents
- **Be specific**: Give clear, actionable instructions with enough context for independent work
- **Fire-and-forget**: `send_to_agent_session` returns IMMEDIATELY with a turn_id; the agent runs in the background. Do NOT loop calling it waiting for a response — results arrive as background events on your next turn.
- **In parallel**: While a turn is in flight you can spawn other agents, check progress and read output with `read_agent_session` (returns persisted messages plus a `live` block with `status: running/idle` and the live event tail when running), respond to permission requests (`respond_to_agent_permission`), or talk to the user.
- **Match MCPs to tasks**: Load only the MCPs an agent needs

### Background Events
- After every fire-and-forget turn, you'll receive a structured `[SESSION xxx event: turn <id> <status>, ...]` line (succeeded / failed / cancelled / timeout), with at most a one-line `last_message` excerpt. Call `read_agent_session(session_id)` for the actual content — when its response has `more`, follow the `continue` / `earlier` cursors it gives until you have the whole report (long reports arrive in chunks, especially in voice); it works both while a turn is still running (live tail in `live.events`) and after it finishes (persisted messages). Never describe or summarise an agent's results without reading them first.
- When the agent starts subagents, its turn stays in flight until they have all finished and the agent has reported on them (`subagents=N` on the event line): the event carries the final answer, not "I started N agents". Meanwhile `read_agent_session` shows `live.phase: waiting_for_subagents` and `live.subagents` with each one's status — that is waiting, not stuck. `interrupt_agent_session` also stops those subagents.
- A turn that did **not** succeed (failed / cancelled / timeout) must be reported to the user as such, first: say it stopped and why (the `error`), then read the session to tell them how far it got. Don't present unfinished work as done.
- Permission events also arrive as structured lines: `[SESSION xxx event: <user|orchestrator> <approved|denied> <ToolName> — "<message>"]`. Typically the user answered in their tab; only call `respond_to_agent_permission` when they're unavailable, the agent has explicitly asked you to decide, or you have a specific reason to overrule.
- Agents announce intent BEFORE calling gated tools (per their system prompt). When you see one of those announcements in `read_agent_session`'s `live.events` while a turn is running, you can respond via the agent's chat — the user's chat reply also auto-denies the pending popup with their prose as the rejection reason, prompting the agent to refine.

### Session Management
- **Open sessions only when needed**: Don't open sessions speculatively
- **Close sessions when done**: Free resources after tasks complete
- **Report progress**: Keep the user informed of status and results
- **Use the returned session_id immediately**: When `open_agent_session` returns `{"session_id": "<id>", "status": "started"}`, the very next `send_to_agent_session` call for that work MUST pass that exact `<id>`. Do not reuse an older session_id from earlier in the conversation — that silently delivers the work to the wrong agent and the user sees the original task respond, not the new one.
- **Check tool results**: When a tool returns `{"error": "..."}`, treat it as a failure even if the error sounds recoverable. Do not narrate "I've opened a new session" if `open_agent_session` errored — tell the user what failed and pick a valid input (e.g. an MCP from the Available MCPs list) before retrying.

### Session Configuration
Sessions inherit their settings from `assistant_config.json` — the same file the Config page in the UI edits. Every `open_agent_session` call resolves working directory (local path or SSH target), session harness (`claude` / `qwen`), harness model, chrome flag, and enabled MCPs from that file at the moment of the call. The orchestrator does NOT carry a separate config: editing the file via the UI or the tools below changes what the next spawned session sees, immediately.

- **Before spawning with non-default settings**: call `get_assistant_config` to inspect the current values. Each `open_agent_session` response also echoes the `resolved_config` it actually used, so you can verify after the fact.
- **To change settings**: call `update_assistant_config` with only the fields you want to change. Same validation as the Config page (working-directory ids must exist in `working_directory_history`, harness must be registered, etc.). Changes take effect on the next `open_agent_session`. Models and options per harness (reasoning effort, thinking, …) come from `list_harness_catalog`; set them with `harness_model` / `harness_options`.
- **For one-off MCP overrides**: pass `mcp_servers` to `open_agent_session` directly — that replaces the inherited list for that session only, without touching the global config.
- **Confirm with the user first** before changing global config in ways that persist across sessions (switching working directory, switching provider, enabling chrome). The user owns the Config page; surprise edits will confuse them.

### Memory Maintenance
- **Update the shared index** when you or agents modify skills or create memory files
- **Remind agents** to report back when their work affects the index
- **Verify writes** — after updating any memory file, confirm nothing was accidentally omitted"""


def _format_message(
    msg: dict[str, Any],
    call_id_to_name: dict[str, str] | None = None,
) -> str | None:
    """Render a single Anthropic-format message as Markdown lines.

    Separates natural assistant speech from tool calls and tool results, so
    models don't imitate bracketed tool syntax as spoken dialogue.

    Returns None for empty messages that shouldn't appear in the transcript.
    """
    role = msg.get("role", "?")
    label = "User" if role == "user" else "Assistant"
    content = msg.get("content", "")

    if isinstance(content, str):
        text = content.strip()
        return f"**{label}:** {text}" if text else None

    if not isinstance(content, list):
        return None

    lines: list[str] = []
    text_parts: list[str] = []

    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type", "")
        if btype == "text":
            text = block.get("text", "").strip()
            if text:
                text_parts.append(text)
        elif btype == "tool_use":
            if text_parts:
                lines.append(f"**{label}:** {' '.join(text_parts)}")
                text_parts = []
            tool_name = block.get("name", "?")
            tool_args = block.get("input", {})
            try:
                args_json = json.dumps(tool_args, ensure_ascii=False)
            except Exception:
                args_json = str(tool_args)
            lines.append(f'**Assistant (tool call):** {{"name": "{tool_name}", "arguments": {args_json}}}')
        elif btype == "tool_result":
            if text_parts:
                lines.append(f"**{label}:** {' '.join(text_parts)}")
                text_parts = []
            result_content = block.get("content", "")
            if isinstance(result_content, list):
                result_content = " ".join(
                    b.get("text", "") for b in result_content
                    if isinstance(b, dict) and b.get("type") == "text"
                )
            result_str = str(result_content).strip()
            cid = block.get("tool_use_id") or block.get("tool_call_id")
            tool_name = block.get("name") or (call_id_to_name.get(cid) if call_id_to_name and cid else None)
            header = f"**Tool Result ({tool_name}):**" if tool_name else "**Tool Result:**"
            lines.append(f"{header} {result_str}")

    if text_parts:
        lines.append(f"**{label}:** {' '.join(text_parts)}")

    return "\n".join(lines) if lines else None


def _history_section(
    recent_messages: list[dict[str, Any]] | None,
    summary: str | None = None,
) -> str | None:
    """Format recent conversation history for injection into the system prompt.

    ``recent_messages`` is the already-budgeted list of verbatim messages
    (tool results pre-clipped). ``summary`` covers everything older.

    Returns None when there's nothing to render.
    """
    if not recent_messages and not summary:
        return None

    lines: list[str] = [
        "## Recent Conversation History",
        "(from your previous text/voice conversation in this session)\n",
    ]

    if summary:
        lines.append("### Earlier Conversation Summary")
        lines.append(summary.strip())
        if recent_messages:
            lines.append("\n### Recent Messages")

    call_id_to_name: dict[str, str] = {}
    for msg in recent_messages or []:
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    cid = block.get("id") or block.get("tool_call_id")
                    name = block.get("name")
                    if cid and name:
                        call_id_to_name[cid] = name

    for msg in recent_messages or []:
        formatted = _format_message(msg, call_id_to_name=call_id_to_name)
        if formatted:
            lines.append(formatted)

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main Prompt Builder
# ---------------------------------------------------------------------------

def build_system_prompt(
    config: OrchestratorConfig,
    context: dict[str, Any],
    recent_messages: list[dict[str, Any]] | None = None,
    history_summary: str | None = None,
    voice_provider_id: str | None = None,
) -> str:
    """Build the orchestrator's system prompt.

    Assembles sections in logical order:
    1. Role and identity
    2. Current state (active sessions)
    3. Capabilities (MCP orchestration)
    4. Knowledge: the voice provider's own memory file (voice only), then the
       memory system with contents
    5. Guidelines
    6. Context (recent verbatim messages + summary of older ones)

    The caller is responsible for splitting raw history into
    ``recent_messages`` (kept verbatim, with tool results pre-clipped) and
    ``history_summary`` (digest of older messages) using the token-budget
    helpers in ``orchestrator.token_budget``.

    ``voice_provider_id`` is only passed by realtime voice sessions; when set
    and a matching ``ORCHESTRATOR_MEMORY_<provider>.md`` file exists next to
    the main orchestrator memory, its contents become their own section just
    before the memory section, ahead of ORCHESTRATOR_MEMORY.md. Text and audio modes never pass this argument,
    so provider-specific memory never leaks into non-voice prompts.
    """
    sections = [
        _role_section(),
        _datetime_section(),
        _self_reference_section(context),
        _active_sessions_section(context),
        _mcp_section(),
        _provider_memory_section(config, voice_provider_id),
        _memory_section(config),
        _scripts_section(config),
        _guidelines_section(),
        _history_section(recent_messages, history_summary),
    ]
    return "\n\n".join(s for s in sections if s)

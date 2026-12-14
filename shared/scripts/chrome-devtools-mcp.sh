#!/usr/bin/env bash
# Usage: chrome-devtools-mcp.sh [extra chrome-devtools-mcp args...]
# Description: Launch the chrome-devtools MCP server portably on any Archie machine.
#
# `.mcp.json` is tracked in git and shared by every machine, but two things it
# needs are NOT the same everywhere:
#
#   * where npx lives — the laptop runs Node from nvm, the cloud server from
#     /usr/bin. Hard-coding the laptop's nvm path made the MCP server fail to
#     start on the server with "cannot find npx".
#   * whether Chrome can open a window — the laptop has a display, the cloud
#     server has none, so Chrome must run headless there.
#
# This wrapper resolves both at launch time, so `.mcp.json` can stay machine
# independent (it points here by absolute path, which is identical on every
# machine by design — see docs/infrastructure/topology.md).
#
# Note the headless caveat in docs/operations/working-rules.md: a headless
# screenshot does not prove CSS 3D or layout. Visual checks belong on a machine
# with a display.
set -euo pipefail

# chrome-devtools-mcp needs Node >= 20. Pick the newest node that qualifies:
# whatever is already on PATH if it is new enough, else the highest nvm version.
# (Don't just take the first nvm directory — the laptop has v16 through v24
# installed and the glob is alphabetical, so that picks v16 and the server
# refuses to start.)
MIN_MAJOR=20

node_major() {   # $1 = node binary; prints its major version, or nothing
    "$1" --version 2>/dev/null | sed -n 's/^v\([0-9]\{1,\}\)\..*/\1/p'
}

pick_node_bin() {
    local current major
    current=$(command -v node 2>/dev/null || true)
    if [ -n "${current}" ]; then
        major=$(node_major "${current}")
        if [ -n "${major}" ] && [ "${major}" -ge "${MIN_MAJOR}" ]; then
            dirname "${current}"
            return 0
        fi
    fi
    local dir
    while IFS= read -r dir; do
        [ -x "${dir}/node" ] || continue
        major=$(node_major "${dir}/node")
        if [ -n "${major}" ] && [ "${major}" -ge "${MIN_MAJOR}" ]; then
            printf '%s\n' "${dir}"
            return 0
        fi
    done < <(ls -d "${HOME}"/.nvm/versions/node/*/bin 2>/dev/null | sort -Vr)
    return 1
}

if node_bin=$(pick_node_bin); then
    PATH="${node_bin}:${PATH}"
else
    echo "chrome-devtools-mcp.sh: no Node >= ${MIN_MAJOR} found (checked PATH and ~/.nvm)" >&2
    exit 1
fi
export PATH

args=(-y chrome-devtools-mcp@latest --isolated --viewport 1440x900)

# No display → headless. Chrome's own sandbox works on both machines, so we
# deliberately do NOT pass --no-sandbox.
if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
    args+=(--headless)
fi

exec npx "${args[@]}" "$@"

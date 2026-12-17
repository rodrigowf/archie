---
name: cloud-server
category: archie/infrastructure
tags: [cloud, server, lightsail, aws, tailscale, systemd, tailnet, firewall, 24-7]
created: 2026-12-14
modified: 2026-12-14
summary: The cloud VM that runs Archie 24/7 — why it replaced the Jetson, what runs on it, and how it is reached.
source: curated (from the 2026-12-11/12 migration; verified against the running server 2026-12-14)
references:
  - topology.md
  - jetson-server.md
  - deployment.md
  - context-sync.md
  - installation.md
  - ../operations/troubleshooting.md
  - ../architecture/backend.md
---

# The cloud server

Since **2026-12-11** Archie's 24/7 backend runs on a cloud VM instead of a machine in the house.
The [Jetson](jetson-server.md) held that role until it was physically damaged along with the
router port it depended on; rather than repair a single point of failure sitting on a home LAN,
the server moved somewhere whose uptime does not depend on the house at all.

The private specifics of Rodrigo's instance — provider account, hostnames, addresses, keys — are
in `context/memory/deployment/`, not here. This doc describes the **shape** of the deployment so
the design is reproducible.

## Why a cloud VM

| Property | Jetson | Cloud VM |
|---|---|---|
| Depends on the house LAN / power | yes | no |
| Reachable when Rodrigo is out | only via the tailnet, if the house is up | always |
| CPU | 4× Cortex-A57 @1.43 GHz (aarch64) | 2 modern x86_64 vCPU |
| RAM | 4 GB shared with the GPU | 8 GB + 4 GB swap |
| Storage | SD card | SSD, >100 GB free |
| Can build the web dists | **no** (glibc too old for Node 20+) | **yes** (Node 26) |
| Cost | hardware already owned | a fixed monthly bill |

The practical wins beyond uptime: the box builds its own web dists, so the
"build on the laptop and rsync" step in [deployment.md](deployment.md) is gone, and indexing and
search are several times faster on an SSD than on the Jetson's SD card.

No GPU is needed. Transcription is API-based (`backend/transcription/registry.py`) and the only
model that runs locally is the MiniLM embedder behind search.

## Sizing

A 2 vCPU / 8 GB VM with ~160 GB of disk is comfortable for one user. What consumes the resources:

- **RAM** — each agent CLI subprocess is a few hundred MB, and the warm search server holds the
  embedding model (~1.5 GB). Several concurrent sessions plus the search server fit in 8 GB; swap
  is there for the spikes.
- **Disk** — the repo, the venv (~6 GB with torch) and `context/` (tens of GB and growing with
  recordings and media).
- **CPU** — bursty. Idle most of the time, with spikes on indexing and on agent turns, which makes
  a burstable instance class a good fit.
- **Bandwidth** — voice relay is the only bulky traffic, roughly 0.35 GB per hour of conversation.

Pick a region close to the user: the backend sits in the path for the WebSocket voice relay and
for every UI request, so latency is felt directly.

## Access model: the tailnet door

The tailnet is the primary and preferred way in, and the only one most devices use. Since
2026-12-17 there is a **second door on the public IP** for devices too old to run Tailscale,
gated by mutual TLS — see [public-access.md](public-access.md). The two are independent: the
tailnet path below is untouched by it, and nothing here changes for the phone, TV or laptop.

The tailnet design is:

1. The backend binds `127.0.0.1` only.
2. `tailscale serve` terminates TLS on the tailnet interface and proxies to the backend:
   `tailscale serve --bg https / http://127.0.0.1:8765`, published at
   `https://archie-server.<tailnet>.ts.net`. This yields a **real, publicly-trusted certificate**,
   replacing the Jetson's self-signed one and its browser warnings.
3. The cloud firewall allows **UDP 41641** for WireGuard direct connections. Tailscale still
   works without even that rule (it falls back to DERP relays), but allowing it keeps
   connections direct. TCP 22 and 80 are closed. TCP 443 is open *only* because of the
   mutual-TLS door in [public-access.md](public-access.md); before that it was closed too, and
   closing it again is one `aws lightsail close-instance-public-ports` call.
4. SSH goes over the tailnet address with a key; `sshd` is key-only
   (`passwordauthentication no`). Closing public TCP 22 does not affect this — tailnet traffic
   arrives inside the WireGuard tunnel, not through the public interface.

The device credential is therefore the **Tailscale node key**: a device can reach Archie if and
only if it is a node Rodrigo authorised in the tailnet. There are no application passwords, which
suits a single-user system. The browser-origin guard in `backend/api/guard.py` already trusts
`*.ts.net` as a Host suffix, so serving under the tailnet name needs no code change.

### Things to get right

- **Disable node-key expiry for the server** in the Tailscale admin console. Tailscale expires node
  keys roughly every 180 days; when that happened to the Jetson it silently dropped off the tailnet
  and looked like a network fault. With the public ports closed there is no LAN fallback, so an
  expired key means no way in until you reopen a port from the provider's console.
- **Tailscale SSH is a trap for automation here.** Under the default tailnet ACL it runs in `check`
  mode, which demands periodic browser re-authentication — that breaks context-sync and every
  other key-based automation. Plain key-based SSH over the tailnet is the better fit. (`tailscale
  set --ssh` also refuses while you are connected over Tailscale, since it would reroute the live
  session.)
- **Keep a documented way back in.** The provider's firewall is managed from a web console, so a
  port can always be reopened from a browser without access to the box. Keeping the distro's
  default cloud user alongside the real one gives a second key-based login.

### Devices that cannot join the tailnet

Tailscale's clients require Android 8+ / iOS 15+. Older peripherals (the reference deployment's
iPad mini 2 on iOS 12 and the Galaxy A300M on Android 5) therefore **cannot reach a tailnet-only
server directly**. The options are:

1. **A second door on the public IP, gated by mutual TLS** — what this deployment chose, on
   2026-12-17. A private CA issues one client certificate per device; Caddy requires and verifies
   it, so anyone without one fails the TLS handshake. Full design, and the traps:
   [public-access.md](public-access.md). It also works away from home, which the LAN options
   below do not.
2. An always-on LAN box (a Pi, a mini PC) running `tailscaled` plus a reverse proxy at the address
   those devices already point at. They need no changes at all, but it only helps on the LAN.
3. Retire them.

A microcontroller (ESP8266/ESP32-class) is **not** a substitute: it cannot terminate TLS or proxy
real traffic. Neither is a spare Android phone — the Android Tailscale client cannot advertise
subnet routes.

## What runs on the box

| Unit | Role |
|---|---|
| `archie-backend.service` (system) | The backend, via `context/scripts/run.sh -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8765`. `Restart=on-failure`, enabled at boot |
| `context-sync.service` (**user**) | Bidirectional `context/` sync with the laptop — see [context-sync.md](context-sync.md). Needs `loginctl enable-linger` |
| `tailscaled.service` | Tailnet membership and `tailscale serve` |

**There is no nginx.** `tailscale serve` does the TLS termination the Jetson used nginx for.

Always invoke the backend through `run.sh` rather than calling the venv's python with hand-copied
`Environment=` lines. `run.sh` is the single place that sets `PYTHONPATH` and `CLAUDE_CONFIG_DIR`
and sources `context/.env`; a unit that duplicates that drifts the moment `run.sh` changes.

### Install layout

Use the **same absolute install path as every other machine** (`/home/<user>/assistant`), with a
user of the same name. Claude Code and Qwen Code key their session storage on the mangled absolute
cwd (`/home/rodrigo/assistant` → `-home-rodrigo-assistant`), so a different path quietly breaks
cross-machine session resume — see [topology.md](topology.md). Cloud images ship with their own
default user (`ubuntu`, `ec2-user`, …); create the real user and move the install **before**
transferring the bulk of `context/`.

If you do move the install, **recreate the venv** rather than moving it: the scripts in
`.venv/bin/` carry absolute shebangs.

### Dependencies

Install the backend requirements plus the provider extras actually in use
(`requirements-claude.txt`, `-anthropic.txt`, `-openai.txt`), and the agent CLIs
(`claude`, `qwen`, `gemini`, `codex`) **globally**, so they land on systemd's default `PATH` —
a CLI installed under `~/.local/bin` or an nvm prefix is invisible to the service.

Claude authenticates from `CLAUDE_CODE_OAUTH_TOKEN` in `context/.env`, which is synced, so a new
machine needs no interactive login — see the auth section of [deployment.md](deployment.md).

Two dependency traps found when building this server from scratch, both now fixed in the
requirements files but worth knowing as a class of bug: a package that only ever arrived
*transitively* (`orjson`, `python-multipart`, `onnxruntime`) is absent from a clean resolve, and
the failure surfaces far from the cause — a missing `onnxruntime` made every `/api/config` request
return 500 from `orchestrator/voice_vad.py`, which merely looks like "the Settings page is broken".

### Browsers on the server

There are two browser paths in Archie and the server only provides one of them. Keep them apart:

| Path | Browser | Lives on | Use |
|---|---|---|---|
| `chrome-devtools` MCP (`/debug-app`) | a throwaway, logged-out Chrome | **the server** | Testing Archie's own UI, scraping a public page, performance traces |
| `/browser-control` skill + the browser extension | Rodrigo's **real, logged-in** Chrome | the laptop | Anything needing an account session |

Installing Chrome on the server therefore adds automation, not access to logged-in sites. The
logged-in path still reaches the laptop's Chrome through `BROWSER_HOST_SSH` in `context/.env`,
which works from the server as long as the laptop is on the tailnet.

Two details make this work headlessly:

- **Chrome's own sandbox is fine** on a current Ubuntu cloud image even with
  `kernel.apparmor_restrict_unprivileged_userns=1`, because the Chrome package ships an AppArmor
  profile. Do not reach for `--no-sandbox`.
- **`.mcp.json` is tracked in git and shared by every machine**, so it must not hard-code a
  machine-specific Node path or assume a display. It points at
  `shared/scripts/chrome-devtools-mcp.sh`, which picks the newest Node ≥ 20 (PATH first, then the
  highest `~/.nvm` version) and adds `--headless` when there is no `DISPLAY`. The absolute path in
  `.mcp.json` is safe precisely because every machine installs to the same path.

Remember the caveat in [working-rules.md](../operations/working-rules.md): a headless screenshot
does not prove CSS 3D or layout, so visual verification still belongs on a machine with a display.

### Unattended upgrades

Cloud distro images usually enable `unattended-upgrades`. It will restart the backend during its
nightly window. That is harmless — and a decent proof that the service recovers on its own — but it
means the backend can bounce without anyone touching it. The Jetson had those timers disabled
deliberately; decide which behaviour you want rather than inheriting the default by accident.

## Backups

`context/` is mirrored continuously to the laptop by [context-sync](context-sync.md), so the data
that matters survives losing the instance. The instance's *own* configuration — units, Tailscale
state, installed packages — is not covered by that; a provider-side snapshot is the cheap way to
cover it.

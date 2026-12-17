---
name: devices
category: archie/devices
tags: [devices, reference-deployment, jetson, laptop, samsung-a300m, poco, ipad, fire-tv, iphone, adb, lan]
created: 2026-04-14
modified: 2026-12-14
summary: The reference deployment — every machine and device, its role, address, client app, access path and driving skill.
source: curated (consolidated from memory notes assistant/devices/peripheral_devices.md, assistant/infrastructure/features_and_integrations_summary.md (device table), assistant/infrastructure/repo_layout_cutover_2026_10.md, assistant/android/android_device_project.md, ORCHESTRATOR_MEMORY.md (Devices); verified against code 2026-10-06)
references:
  - ../infrastructure/topology.md
  - ../infrastructure/jetson-server.md
  - ../infrastructure/ssh-remote-execution.md
  - ../voice/architecture.md
  - ../clients/web.md
  - ../clients/android.md
  - ../clients/android-device.md
  - ../clients/browser-extension.md
  - ../clients/legacy-apps.md
  - fire-tv.md
  - photo-servers.md
  - ../voice/wake-word.md
  - ../voice/lifecycle.md
  - ../integrations/visualizations-and-sharing.md
---

# Devices — the reference deployment

Archie is one backend (since 2026-12-11 a **cloud server**, before that the Jetson) with several
client surfaces around the house. Clients reach the backend over the **tailnet**; nothing is
exposed to the public internet. This page is the single table of what runs where in the reference
deployment; machine-level detail for the computers is in
[topology.md](../infrastructure/topology.md) and [cloud-server.md](../infrastructure/cloud-server.md).

> **The move off the LAN changed what each device can reach.** A client reaches the server either
> as a tailnet node or through the mutual-TLS door on the public IP. Since 2026-12-17 the laptop,
> the POCO and the Fire TV all use the **public door** by preference (each with its own client
> certificate); the tailnet remains as the fallback and as the path for agent SSH. The laptop, the
> POCO and the
> Fire TV are tailnet nodes. The **iPad mini 2 (iOS 12) and the A300M (Android 5) cannot run
> Tailscale at all** (it needs iOS 15 / Android 8) and use the second door instead, each with its
> own client certificate — see [public-access.md](../infrastructure/public-access.md). The LAN
> addresses below remain correct for adb and for device-to-device traffic.

| Device | Role | OS | LAN address | Runs | Reached by | Skill |
|---|---|---|---|---|---|---|
| **Cloud server** | 24/7 server hub: backend, orchestrator, web app, search | Linux (x86_64), 8 GB RAM | tailnet only (not on the LAN) | `archie-backend.service` (uvicorn on 127.0.0.1:8765) behind `tailscale serve` on 443 | `ssh rodrigo@<tailnet-addr>`; `https://archie-server.<tailnet>.ts.net/` | `/server-management` |
| **Jetson Nano** *(retired 2026-12-11)* | Was the 24/7 server hub until hardware damage | Linux for Tegra (aarch64), 4 GB RAM | `192.168.0.200` (static) | — | — | — |
| **Laptop** | Development, builds, heavier workloads; Chrome host for browser control; the only machine with adb reach to the LAN devices. Chrome reaches the server over the **public door** with client certificate `rodrigo-laptop` | Linux | `192.168.0.230` (static) | Same repo at `~/assistant`; local backend on 8765 when needed; `browser_daemon.py` on 127.0.0.1:8766 | local; `ssh rodrigo@192.168.0.230` | `/debug-app`, `/android-dev`, `/browser-control` |
| **Samsung Galaxy A300M** (SM-A300M) | Dedicated always-on voice terminal ("Archie lite") in the living room | Android 5.0.2 (API 21), 888 MB RAM | `192.168.0.225` (static) | Lite app `com.assistant.peripheral` ([android.md](../clients/android.md)) + companion `com.assistant.device` ([android-device.md](../clients/android-device.md)) | adb USB serial `06e4f224` or WiFi `192.168.0.225:5555` | `/android-dev` |
| **POCO X7 Pro** | Rodrigo's personal phone: Archie on the go. Reaches the server over the **public door** with client certificate `poco-x7-pro` ([public-access.md](../infrastructure/public-access.md)); the tailnet entry is kept as a fallback | Android 15 / HyperOS 2 | DHCP | Main app `com.assistant.archie`; the old `com.assistant.peripheral` v1.0.9 still installed (wake word off) | adb USB serial `HAOF4P8XLJ9DQCPJ` | `/android-dev` |
| **iPad mini 2** | Stationary visual peripheral: watch sessions and the orchestrator, chat. Cannot run Tailscale (iOS 12), so it uses the mutual-TLS door ([public-access.md](../infrastructure/public-access.md)) with a client certificate installed as an iOS profile | iOS 12 / Safari 12 | DHCP | Web compat build ([web.md](../clients/web.md)) | `https://<server public IP>/compat/` | — |
| **Fire TV Stick** (AFTKM) | Large-screen display: visualizations, web pages, media apps. Reaches the server over the **public door** with client certificate `fire-tv`; entering that address **replaced** its server list, so it currently has no tailnet fallback | Fire OS (Android 11) | `192.168.0.192` (DHCP, may change; found by MAC — was `.16` before 2026-10-27) | TvServerHub launcher `com.example.tvserverhub` ([fire-tv.md](fire-tv.md)) | adb `192.168.0.192:5555` | `/connect-tv`, `/tv-remote`, `/tv-dev`, `/create-viz` |
| **iPhone 11** | Media capture; photo library served over the LAN | iOS (latest) | DHCP (last seen `192.168.0.34`) | Pythonista 3 photo server on port 3691 ([photo-servers.md](photo-servers.md)) | `http://<iphone-ip>:3691` | `/iphone-photos` |

The skills are agent runbooks in `context/skills/<name>/SKILL.md` (private repo).

## Per-device notes

**Cloud server.** Runs the backend under systemd; restart only with
`sudo systemctl restart archie-backend.service` (never by killing the PID). Unlike the Jetson it
has Node, so it builds its own web dists; APKs are still built on the laptop. Code arrives by
`git pull`, `context/` by the context-sync service. Details:
[cloud-server.md](../infrastructure/cloud-server.md).

**Jetson Nano (retired).** Kept powered down; still the reference for restoring a small
always-on box. Details: [jetson-server.md](../infrastructure/jetson-server.md).

**Laptop.** Same install path (`~/assistant`) as the server, so session cwds and paths are
identical on both and sessions resume on either. Heavy jobs (Gradle, npm builds, emulators) run
one at a time behind `/tmp/archie-locks/*.lock` with `nice -n 15` — see
[android.md](../clients/android.md). The server can spawn Claude sessions here over SSH
([ssh-remote-execution.md](../infrastructure/ssh-remote-execution.md)), which is also how
browser-control commands reach the laptop's Chrome ([browser-extension.md](../clients/browser-extension.md)).

**Samsung A300M.** The permanent "face" of Archie: wake word ("wake up" → realtime voice;
"hello my friend, …" → one-shot voice message, see [wake-word.md](../voice/wake-word.md)),
voice in/out, the last exchange on screen. The companion keeps it alive (watchdog, launch on
boot, DND, WiFi ADB). Its static IP was set on the device and chosen high (`.225`) so a fresh
DHCP lease never collides with it; WiFi ADB still needs `adb tcpip 5555` over USB after every
reboot, and its USB port is flaky, so WiFi is the preferred deploy path. Low RAM drives most
design rules of the lite app ([android.md](../clients/android.md), "A300M constraints").

**POCO X7 Pro.** Personal device with personal data and social-media apps. Any automation on it
— especially social-media apps — happens only on Rodrigo's explicit request; check the
foreground app before screenshots and ask before device tests. No companion app: no watchdog or
boot launch; after a reboot or app update, wake word resumes once the app is opened.

**iPad mini 2.** Safari 12 cannot run the main build, so it uses `/compat/` (the same app,
compiled for Safari 12 with low-end mode always on). No voice on the iPad — chat and visual
monitoring only. With no DevTools, the page reports errors to `POST /api/debug/log` →
`logs/remote_console.log` on the server. Documents are shared to it as links under
`context/public/` ([visualizations-and-sharing.md](../integrations/visualizations-and-sharing.md)).

**Fire TV.** Custom launcher (TvServerHub) with a WebView that can open any URL, plus a
self-managed "screensaver" that returns to the launcher after 80 s idle. The web and Android
apps' "Show on TV" button and the `/create-viz` skill display visualizations there
([fire-tv.md](fire-tv.md)).

**iPhone.** A single-file Python server run inside Pythonista exposes the photo library as a
REST API; it works only while Pythonista is in the foreground ([photo-servers.md](photo-servers.md)).

## The living-room voice setup

In daily use Rodrigo speaks to the A300M across the living room, watches the multi-tab sessions
on the iPad, and develops on the laptop.

- The A300M drives **wired external speakers and a wired microphone**, tested up to about
  **7 m** from the speaker.
- At that distance quieter speech and longer pauses made the server-side VAD cut turns short;
  the backend's Silero VAD waits **2.5 s** of silence before ending a turn
  (`backend/orchestrator/voice_vad.py`, `min_silence_duration_ms = 2500`). Distance still makes
  cut-offs more likely than at arm's length.
- The assistant hearing itself through the speakers is handled by echo ducking on the device
  (mic gain reduced while the assistant speaks) and drain-then-restore logic on the server — see
  [voice/architecture.md](../voice/architecture.md) and [voice/lifecycle.md](../voice/lifecycle.md).
- The A300M's Samsung audio HAL needs `MODE_NORMAL` (not `MODE_IN_COMMUNICATION`, which routes
  to the earpiece even with wired speakers attached) and cues on `STREAM_MUSIC`.

## Network notes

- Clients reach the server over the **tailnet**, from anywhere — the LAN is no longer the
  boundary, and Archie works away from the house. Devices that cannot join the tailnet cannot
  reach it at all.
- **The certificate problem is gone.** `tailscale serve` presents a publicly-trusted certificate
  for the server's `*.ts.net` name, so there is no click-through exception and no private CA. The
  Jetson's self-signed certificate used to break contexts with no UI (an extension service
  worker's `wss://`, some WebViews), which is why some integrations still use plain HTTP on
  loopback.
- Microphone and WebRTC in a browser require a secure context: open the web app over `https://`
  (or `localhost`) on devices that use voice.

## History

- 2026-04: the Jetson became the 24/7 server; the A300M became the dedicated terminal with the
  old peripheral app and the companion; the iPad got the old compat build.
- 2026-07-22: the A300M got its static IP `192.168.0.225`.
- 2026-10-05: the two phones started running different apps — the A300M the lite app (installed
  in place, same package), the POCO the new main app — and the iPad's `/compat/` URL started
  serving the new web app's compat build ([legacy-apps.md](../clients/legacy-apps.md)).
- 2026-10-27: after the move to a new network, the laptop went from DHCP to the **static IP
  `192.168.0.230`** (it had drifted `.28` → `.38`, which broke Jetson→laptop `context-sync`,
  `BROWSER_HOST_SSH` and the `Laptop (Desktop)` SSH working directory — all repointed). The Fire TV
  moved `.16` → `.192` (still found by MAC `90:39:5f:bd:1f:13`). The A300M was offline: its static
  `.225` is still reserved for it, but it holds credentials for the **old** WiFi SSID and cannot
  rejoin unaided.

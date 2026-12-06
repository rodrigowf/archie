---
name: disk-space
category: archie/operations
tags: [disk, cleanup, jetson, logs, rsyslog, conda, git-gc, maintenance]
created: 2026-12-05
modified: 2026-12-05
summary: Where the Jetson's 59 GB disk goes, the safe cleanup order, and the kern.log spam filter.
source: curated (2026-12-05 cleanup session — disk at 87 %, freed 11 G)
references:
  - troubleshooting.md
  - working-rules.md
  - ../infrastructure/jetson-server.md
  - ../infrastructure/context-sync.md
---

# Disk space on the Jetson

The Jetson's root filesystem is a **59 GB eMMC** (`/dev/mmcblk0p1`) with no second volume — every
cache, log, model and media file shares it. On 2026-12-05 it hit **87 % (49 G used, 7.6 G free)**.
Nothing single-handedly caused it; a dozen caches and logs had each grown unattended.

## Where the space goes

Measure with `du -xhd1 <dir> | sort -rh | head` (the `-x` keeps it on one filesystem). The
standing big consumers, largest first:

| Path | Typical size | Nature |
|---|---|---|
| `~/miniconda3` | 9.9 G → 5.5 G | **7.4 G was `pkgs/`** — download tarballs plus extracted packages, incl. two full Rust toolchains (2.9 G). Conda supplies the *interactive* `python3` on `PATH`, but **not** Archie's — see the note below; the caches around it are reclaimable (step 3) |
| `context/memory/projects/<video project>` | 3.8 G | Media projects living inside the memory wiki — raw phone clips plus every render version. See the warning below |
| `context/public/` | 4.2 G | Served visualizations; `avatar-pipeline/` alone is 1.7 G |
| `/tmp` | up to 2 G | Agent scratch dirs (`*-shots-*`, `*-pages-*`, hash-named dirs), ~22 MB each, never cleaned up |
| `logs/voice/` | 1.9 G | Raw `*.mic.wav` voice captures, one per voice session, up to 270 MB each. The `.log` files beside them are tiny and are cited by tests |
| `context/recordings/` | 1.8 G | Per-session recordings |
| `context/.git` | 1.8 G | Mostly **loose** objects — this repo is committed to constantly and rarely packed |
| `~/.cache` | 3.0 G | huggingface 1.7 G, pip 649 M, whisper models 600 M |
| `/var/log` | 1.3 G | See [the kern.log spam](#the-kernlog-spam) |
| `/var/cuda-repo-l4t-10-2-local` | 1.1 G | Local CUDA 10.2 `.deb` repo from the SDK Manager flash. CUDA stays installed without it; it is only needed to reinstall CUDA offline |

## Safe cleanup order

Roughly in increasing order of consequence. The 2026-12-05 run of all of these freed **14 G**
(87 % → 62 %, 7.6 G → 22 G free). Several steps need sudo — on the Jetson that is non-interactive via
`SERVER_PASSWORD` from `context/.env` (pattern documented in private memory under `deployment/`;
note that `curl … | sudo tee` does not work with `sudo -S`, since stdin carries the password).

1. **`/tmp` scratch** (~2 G) — `find /tmp -maxdepth 1 -user rodrigo -mtime +3 ! -name 'claude-ssh-*' ! -name 'archie-locks' -exec rm -rf {} +`.
   Check first that no running process holds anything there. Keep `claude-ssh-*.sh` (live SSH
   session wrappers) and `/tmp/archie-locks` (the `flock` build locks).
2. **Caches** (~1.1 G) — `rm -rf ~/.cache/pip ~/.cache/node-gyp`, `npm cache clean --force`.
   Leave `~/.cache/huggingface` and `~/.cache/whisper` unless desperate: they re-download slowly
   over this link.
3. **conda caches** (~3.7 G) — `conda clean --tarballs --index-cache --yes` first (~1.2 G, pure
   download cache), then `conda clean -p --yes` (~2.5 G: 173 extracted packages no env referenced).
   `-p` is safe despite `pkgs/` hardlinking into `envs/` — conda only removes packages nothing
   links to, and both the `assistant` conda env and `conda` itself verified healthy afterwards.
   Preview with `conda clean -p --dry-run`, which prints the count and size without prompting. The
   3.1 G that survives in `pkgs/` is the in-use, hardlinked set: `pkgs` 3.1 G + `envs` 2.3 G sums
   to 5.5 G total, not 8.8 G, because `du` counts shared data once.

> **Conda is not Archie's Python.** `shared/scripts/run.sh` runs `$PROJECT_DIR/.venv/bin/python`,
> and that `.venv` is **not** a virtualenv at all: it has no `pyvenv.cfg`, reports
> `sys.base_prefix == sys.prefix`, and its `python3.11` is a self-contained 5.6 MB ELF linking only
> system libraries — nothing under `~/miniconda3`. Conda only provides the interactive `python3` on
> `PATH`. Two consequences: a conda cleanup cannot break the backend, and checking backend health
> through `run.sh` does **not** verify the conda env (test it with
> `~/miniconda3/envs/assistant/bin/python` directly). If nothing else on the box needs conda, the
> remaining 5.5 G is a removal candidate — unverified, so confirm with Rodrigo first.
4. **Logs** (~1.2 G) — `truncate -s 0` the active `/var/log/{kern,syslog}.log` rather than deleting
   them, so rsyslog's open file handles stay valid; then drop stale rotations and
   `journalctl --vacuum-size=100M`, `apt-get clean`.
5. **`git gc --prune=now`** on the code repo (~390 M; `.git` 494 M → 107 M). **Check for an
   in-progress rebase first** (`git status`) — in December 2026 the `context` repo sat mid-rebase
   with an autostash, and that one was left alone.
6. **De-duplicate media** — see below.
7. **Stale data** (~2.6 G) — voice `*.wav` older than 30 days (keep the `.log` files: tests cite
   them), `context/.sync-trash/*`, and `apt-get purge cuda-repo-l4t-10-2-local`. Purge the package
   rather than `rm`-ing the directory, or `apt update` breaks on the dangling
   `/etc/apt/sources.list.d/cuda-l4t-10-2-local.list`.

### De-duplicating media: hardlink, don't symlink

`context/public/` and `context/memory/` had **two full copies** of the same 123 render files
(2.3 G). When collapsing duplicates where one copy is served over HTTP out of `context/public/`,
use **hardlinks** (`ln -f`), not symlinks: the files stay indistinguishable from regular files to
the static file server, so no symlink-escape check can reject them. Both trees are on the same
filesystem, so this always works. Git sees no change, because the content is identical.

**Always `cmp` each pair before linking.** In that set, one file matched by name and was a
different video — deleting by name would have lost it silently.

> **Prevention:** heavy media does not belong inside `context/`. It is mirrored live by
> [context-sync](../infrastructure/context-sync.md) and duplicated into `context/public/` to be
> viewed. Put multi-GB projects in a repo-root `projects/<name>/` instead — the same conclusion
> [troubleshooting.md](troubleshooting.md) already records for rsync `.partial` files and aborted
> ffmpeg encodes.

## The kern.log spam

`/var/log/kern.log` reached **328 MB** (plus 281 MB of `syslog`), regenerating ~40 MB/day.
**2.2 M of its 3.5 M lines (63 %)** were one repeating cycle: a USB autosuspend firing roughly
every 3.6 seconds, each round emitting

```
usb usb2: usb_suspend_both: status 0
tegra-pmc: PMC tegra_pmc_utmi_phy_enable_sleepwalk : port 1, speed 0
tegra-xusb 70090000.xusb: entering ELPG
tegra-xusb 70090000.xusb: exiting ELPG done
tegra-xusb 70090000.xusb: Firmware timestamp: …
extcon-gpio-states extcon:extcon@1: Cable state:0, cable id:0
```

`/etc/rsyslog.d/10-drop-tegra-usb-pm.conf` discards those six message shapes with
`:msg, contains, "…" stop`. It is named `10-` deliberately: `/etc/rsyslog.conf` includes
`/etc/rsyslog.d/*.conf` in alphanumeric order, so `10-…` is evaluated before the write rules in
`50-default.conf` and `stop` takes effect. Validate any change with `rsyslogd -N1` before
`systemctl restart rsyslog`.

This treats the **symptom**. The underlying autosuspend thrashing — most likely a device or hub on
the USB bus that will not stay suspended — was never diagnosed. If it is ever fixed, delete the
file so the messages become visible again.

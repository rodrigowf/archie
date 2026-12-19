# The public door: reaching Archie without Tailscale

Archie's 24/7 server is normally reached over the tailnet ([cloud-server](cloud-server.md)).
Two devices cannot do that, and have been offline since the server left the house LAN:

| Device | Why it cannot use Tailscale |
|---|---|
| iPad mini 2 | Tailscale needs iOS 15; the iPad is on iOS 12 |
| Galaxy A300M | Tailscale needs Android 8; the A300M is on Android 5.0.2 |

This page describes the second way in, built for them — a door straight off the internet,
where the credential is a **client certificate** issued by Archie's own CA.

> **Read this before using it.** The API has no login. As `backend/api/guard.py` puts it,
> anyone who can reach it can already run commands through an agent session. On the tailnet
> that is fine, because reachability *is* the authorisation. Exposing the same backend to the
> internet means one credential stands between the world and a shell on the box, with the
> stored API keys inside it. Everything below exists to make that credential hard to obtain
> and instant to revoke. A valid device is **not** restricted to a subset of the API: it
> reaches `/api/env` and `/api/accounts` like any tailnet client.

## Shape

```
Internet ──► <public-ip>:443   ──► Caddy  (bound to the ens5 address ONLY)
                                    │ require_and_verify against Archie's CA
                                    │ stamps X-Archie-Public and the cert fingerprint
                                    ▼
                                 127.0.0.1:8765  (the one backend)
                                    ▲
Tailnet  ──► <tailnet-ip>:443  ──► tailscaled `serve`   ← untouched
```

Two doors, one backend process. Both proxies connect from loopback, so the socket's peer
address distinguishes nothing; the discriminator is a header **only Caddy can set**. Because
Caddy is the sole listener on the public port, "this came from the internet" is a fact about
which door the request walked through rather than an inference from client-controlled data.

`tailscaled` binds 443 on `tailscale0` only, so Caddy taking 443 on `ens5` does not collide
and changes nothing for existing clients.

## Why a private CA instead of Let's Encrypt

There is no domain name. Public CAs issue for names, so a bare IP would need either a
registered domain or Let's Encrypt's short-lived IP certificates — the latter being a
certificate shape that iOS 12 and Android 5 have never seen. Running our own CA removes the
problem rather than working around it:

- **No domain, no DNS, no ACME, and port 80 stays shut.**
- **Ten-year certificates** instead of a 90-day renewal treadmill.
- **The Android 5 trust problem disappears.** Let's Encrypt chains to ISRG Root X1, which
  reached Android only in 7.1.1 — the A300M would never trust it. The question becomes
  "does it trust *our* CA", and it does, because the app ships it.
- **Nothing is published.** A publicly issued certificate appears in Certificate Transparency
  logs within minutes and the endpoint becomes permanently enumerable. A private CA publishes
  nothing.

The cost is that only provisioned devices can connect at all — which is the intended access
model, not a regression.

**If a domain is ever added**, it is additive: point an A record at the same IP and have Caddy
serve a publicly-issued certificate alongside the private one. Nothing already provisioned
changes.

## The credential

`shared/scripts/archie_pki.py` is the CA. It issues the server certificate and one client
certificate per device; `shared/scripts/device_keys.py` lists and revokes them.

```
archie_pki.py init-ca                              # once
archie_pki.py server --ip <public-ip> --ip <nic-ip>
archie_pki.py device ipad-mini-2                   # prints the .p12 and its passphrase
archie_pki.py export-caddy                         # copy CA + server cert into /etc/caddy
device_keys.py list | revoke <name>
```

Everything lives in `context/secrets/pki/` — inside the **private** context repo, so the CA key
is versioned and mirrored to the laptop. That is deliberate: losing it means re-provisioning
every device. The trade-off is that access to that repo is equivalent to being able to mint new
device certificates.

### Compatibility choices that are not accidental

These three are the difference between "works" and "fails with an unhelpful error" on 2014
hardware:

- **RSA, not ECDSA.** Both devices handle P-256 in principle, but RSA 2048 is the path every
  old TLS stack is best tested on, and nothing here is performance-sensitive.
- **The IP goes in `subjectAltName`**, never only in the CN. Host matching has ignored the CN
  for over a decade.
- **Legacy PKCS#12 encryption** (`pbeWithSHA1And3-KeyTripleDES-CBC`, SHA-1 MAC) for the `.p12`
  bundles. Modern tooling defaults to AES-256 + PBKDF2-SHA256, which iOS 12 and Android 5
  simply cannot open.

Server-certificate lifetime defaults to ten years. Apple caps TLS server certificates at 825
days, but that applies to iOS 13+/macOS 10.15+; the iPad here is iOS 12 and the Android clients
do not enforce a cap. Re-issue with `--days 398` if a modern Apple device ever needs to connect.

## Enforcement, in two layers

**Caddy decides whether you may speak HTTP at all.** `client_auth require_and_verify` means a
client without a certificate signed by our CA fails the TLS handshake:

```
no client certificate   → tlsv13 alert certificate required   (never reaches HTTP)
with client certificate → the request is proxied
```

There is no login page to discover, nothing to brute-force, and no 401 to probe.

**`backend/api/public_gate.py` decides which device you are.** Caddy passes the verified
certificate's SHA-256 fingerprint; the gate matches it against `context/secrets/devices.json`
and refuses anything revoked or unknown. The registry is re-read whenever its mtime changes, so
**revocation takes effect on the next request** — no Caddy reload, no restart, no cache.

Splitting it this way is why revocation is instant: Caddy only ever enforces "signed by our CA",
which never changes.

The gate is dormant unless `ARCHIE_PUBLIC_ACCESS=1`, set by a systemd drop-in on the server
rather than in `context/.env` (which is shared with the laptop, where there is no Caddy).
While dormant, a request *carrying* the marker is refused rather than waved through — with no
public listener, that header can only be a forgery.

## Enrolment: the fallback credential

Some clients cannot present a client certificate cleanly. For those,
`backend/api/routes/public.py` offers a per-device bearer token obtained through a one-shot
code (`device_keys.py new-code <device>`), redeemed by opening `https://<public-ip>/enroll#<code>` and
stored as a long-lived `HttpOnly; Secure; SameSite=Lax` cookie.

The design point is that **the thing which travels is nearly worthless**. The token is
unguessable, so the realistic risk is it leaking while being moved onto a device. So the token
is never moved — a code is, and that code is twelve characters (typed on an on-screen
keyboard), single-use, and dead in fifteen minutes. A code found later in a chat log is useless.

It is also *tamper-evident*: if someone redeems your code first, **your own enrolment fails**
and you know immediately. A long-lived shared secret would have been used silently.

The code arrives in the URL **fragment**, which browsers never transmit, keeping it out of
access logs and `Referer`. `HttpOnly` also stops Safari's ITP capping the cookie to seven days.

## WebKit cannot do mutual TLS on a WebSocket

Found on 2026-12-17 with an iPad mini 2 (iOS 12), and the reason there are two public ports.

Safari presents the client certificate on the HTTP/2 connection it uses for REST, and every
REST call succeeds. But **WebSocket does not exist over HTTP/2**, so the browser opens a
*separate* HTTP/1.1 connection for it — and presents no certificate on that one. Caddy's
handshake log shows both halves of the same page load:

```
port 4092  handshake OK, client cert presented   → HTTP/2, /api/sessions etc. all 200
port 4076  handshake → "client didn't provide a certificate"
```

The app shows "Connection lost" while everything else works perfectly. Chrome does *not* have
this problem — it presents the certificate on WebSocket connections and gets 101.

Since the certificate cannot be presented at the TLS layer, such a client has to authenticate
at the **HTTP** layer instead, with the enrolment cookie. That requires a listener which does
not *require* a certificate, hence **port 8443**:

| Port | Client auth | For |
|---|---|---|
| 443 | `require_and_verify` — no certificate, no HTTP | everything that can present one |
| 8443 | `verify_if_given` — certificate optional but validated if offered | WebKit clients |

`verify_if_given`, not `request`: a certificate that *is* offered must still be valid; only its
absence falls through to the cookie. Keeping this on a second port means 443 goes on rejecting
certless clients at the handshake for every other device, rather than weakening one door for all.

### A device may hold both credentials, and usually must

The iPad authenticates by **certificate** for REST and by **cookie** for the WebSocket. Enrolment
therefore must not overwrite an existing `cert_fingerprint` — it did once, and the symptom was
baffling (see below).

### Safari 12 withholds cookies from Vite's `crossorigin` assets

A cookie-only client went **blank** until 2026-12-19. The access log showed why:

```
200   /  ·  /index.html  ·  /compat/  ·  /sw.js  ·  /api/debug/log
401   /assets/index-*.js  ·  /assets/*.css  ·  fonts  ·  polyfills-legacy-*.js
```

HTML loads, JavaScript does not. Vite emits its asset tags with `crossorigin`. Per spec that
still sends credentials for a *same-origin* URL, but **Safari 12 does not** — so every
`/assets/*` fetch arrived unauthenticated and was refused. A client certificate has no such
problem: it authenticates the whole connection and never involves cookie semantics.

**Fixed in the compat build** (`apps/web/vite.config.compat.ts`): a small plugin strips the
attribute. That build exists only for Safari 12, which is also the only browser with the bug, so
the attribute buys nothing there and costs the entire app. The main build keeps it. Nothing is
exempted from the gate — an unauthenticated request for those same assets still gets 401; the
browser simply now sends the credential it already held.

Two things to know if you touch this:

* **Strip it in `closeBundle`, not `transformIndexHtml`.** `@vitejs/plugin-legacy` injects its own
  `<script crossorigin>` tags after any `transformIndexHtml` hook you can register, so an earlier
  hook silently does nothing and the count stays unchanged.
* **`integrity` would need it.** Subresource Integrity requires `crossorigin`; stripping it would
  disable SRI silently. Neither build emits `integrity`, so nothing relies on it today — re-check
  if that ever changes.

Consequence worth planning around: a device can now run on **either** credential alone. That
matters because WebKit stopped offering the iPad's client certificate on 2026-12-19 — the profile
was still installed (CA trust comes from it, and TLS kept succeeding) but every request logged
`NO-CERT`. A device whose certificate silently stops being offered now degrades to the cookie
instead of breaking.

## Two Caddy behaviours that silently break this

Both were found by testing, not by reading the config. Re-check them after any Caddyfile edit.

**1. A site address with a host disables mTLS for IP clients.** Writing
`https://<public-ip>:443 { ... }` makes Caddy attach an SNI matcher to the TLS connection
policy *and* add an empty catch-all policy with **no client authentication**. Clients reaching a
bare IP send no SNI at all (RFC 6066 forbids IP literals there), so they miss the matched policy
and land on the unauthenticated one — a request with no certificate gets a 200. Use a hostless
`:443` address so there is exactly one policy covering every connection:

```bash
caddy adapt --config /etc/caddy/Caddyfile | jq '..|.tls_connection_policies?|values'
# every entry must carry client_authentication
```

Related: client auth also switches on strict SNI-Host enforcement, which answers 421
Misdirected Request to every no-SNI client. `strict_sni_host insecure_off` is correct here —
it guards against a client authorised for one host reusing a coalesced connection for another,
and this server has exactly one host and one client-auth policy.

**2. `header_up -X` is applied *after* `header_up X value`.** Deleting a header you also set
leaves the backend receiving nothing. A bare `header_up` is already a *set* and replaces
whatever the client sent, so the deletion is not merely redundant — it destroys the stamp.

Also note `admin off` means **`systemctl reload caddy` always fails**; restart instead.

**`last_seen` lags.** It is batched and only written on the first public request after a
60-second window, so a device that has just connected can still show `—`. That is bookkeeping,
not evidence: check Caddy's access log for `client_common_name` to see who actually
authenticated.

**A live WebSocket leaves no access-log entry.** Caddy writes the entry when a request
*completes*, so an open WebSocket is invisible there and its absence does not mean it failed.
The backend logs acceptance immediately — `"WebSocket /api/orchestrator/chat" [accepted]` in
`logs/backend.log` — so check there.

**Diagnosing a client that will not authenticate:** TLS handshake failures are logged at DEBUG
and are invisible at the default INFO, so a client silently failing to present a certificate
leaves no trace at all. Add `debug` to the global options block, reproduce, then take it out —
that is how the WebKit behaviour above was found. Access logs are safe to leave on: Caddy
redacts `Cookie` and `Authorization`.

## Switching it off

Any one of these closes the door, in increasing order of bluntness:

```bash
device_keys.py revoke <device>                       # one device, instantly
sudo rm /etc/systemd/system/archie-backend.service.d/public-access.conf
sudo systemctl daemon-reload && sudo systemctl restart archie-backend
sudo systemctl stop caddy
aws lightsail close-instance-public-ports --instance-name <instance> \
  --port-info fromPort=443,toPort=443,protocol=TCP
```

The tailnet path is never touched by any of them, so none can lock you out of the box.

## Provisioning a device

```
archie_pki.py device <name>                       # issues the cert, prints the .p12 passphrase
archie_pki.py ios-profile <name> --password <...> # iOS only: wraps CA + identity in one profile
```

### iOS

iOS cannot import a bare `.p12` as a TLS client identity for Safari — it has to arrive inside a
configuration profile, which is what `ios-profile` builds. Install it, then:

> **Settings → General → About → Certificate Trust Settings → enable full trust for "Archie Root
> CA".** This is not optional. iOS does not fully trust a root that came from a manually
> installed profile until that switch is flipped, and the failure mode without it looks like an
> ordinary certificate error.

The profile embeds the PKCS#12 passphrase, so it is exactly as sensitive as the bundle. Move it
over something trusted.

### Android

`core/network/ArchieTrust.kt` assembles the whole thing: the CA anchor from
`res/raw/archie_ca.pem`, plus key managers from this device's bundle if one is installed. All
three apps call `ArchieTrust.create(app, pins)`, so moving the phone and TV onto this door later
is configuration rather than new code. Both additions are optional and silent — an app with no
bundle behaves exactly as before, which is what keeps the tailnet clients untouched.

The bundle goes in app-private storage, staged through the app's own external directory because
`adb push` cannot write to `filesDir` without `run-as`:

```bash
D=/sdcard/Android/data/<package>/files
adb shell mkdir -p $D
adb push <name>.p12  $D/archie-device.p12
adb push <name>.pass $D/archie-device.pass
# next launch moves both into filesDir and deletes the staged copies
```

**Not `/sdcard/Download`.** Scoped storage has made it unreadable to apps since Android 10, and
it fails by looking *empty* rather than by raising — so the import silently does nothing and the
device comes up with no identity. `ArchieTrust` still checks Downloads as a fallback, because on
the A300M (API 21, legacy storage) that is the only path that works.

A passphrase *file* rather than a settings field is deliberate: the A300M runs unattended with
nobody typing into it, and the file sits in the same app-private storage as the private key it
unlocks.

**Fire OS blocks even that directory for the shell.** `adb push` to
`/sdcard/Android/data/<pkg>/files` is "Permission denied" on Fire OS (API 30), though it works on
stock Android 15. For a debuggable build, go through `run-as` instead:

```bash
adb push <name>.p12  /data/local/tmp/archie-device.p12
adb push <name>.pass /data/local/tmp/archie-device.pass
adb shell "run-as <package> sh -c 'cat /data/local/tmp/archie-device.p12 > files/archie-device.p12 \
                                && cat /data/local/tmp/archie-device.pass > files/archie-device.pass'"
adb shell rm -f /data/local/tmp/archie-device.*
```

Confirm it took — this is the step that fails quietly:

```bash
adb logcat -d | grep ArchieTrust
#   imported archie-device.p12 from /storage/emulated/0/Android/data/<pkg>/files
#   client identity: <name>
```

Then point the app at the public address in **Settings → Connection → Add server**
(`https://<public-ip>`) and tap the new row to make it current. Add rather than edit: keeping the
tailnet entry costs nothing and is the way back if the public door ever breaks.

Client bundles are **never** committed to this repository: they contain a device private key and
this repository is public. They live in the private context repo.

### Desktop Chrome on Linux

Chrome's own certificate manager **cannot do this correctly**, and fails silently. Its
"Trust this certificate for identifying websites" checkbox writes the NSS trust flags `C,,`,
which make the CA trusted for verifying *servers* but not as an acceptable issuer for *client*
certificates — so Chrome never offers the client certificate and the connection just fails. The
UI offers no way to set the missing flag.

Write the NSS database directly instead. The tools live in `libnss3-tools`; if you lack root,
unpack the package locally rather than installing it:

```bash
cd /tmp && apt-get download libnss3-tools && dpkg -x libnss3-tools_*.deb /tmp/nsstools
export PATH=/tmp/nsstools/usr/bin:$PATH

# CT = trusted CA for SSL servers (C) *and* for SSL client authentication (T).
certutil -d sql:$HOME/.pki/nssdb -A -t "CT,C,C" -n "Archie Root CA" -i ca.crt.pem
pk12util -d sql:$HOME/.pki/nssdb -i devices/<name>.p12 -W '<passphrase>'
```

Verify before blaming the browser — these two must both say "certificate is valid":

```bash
certutil -d sql:$HOME/.pki/nssdb -V -n "<name>" -u C   # client auth
certutil -d sql:$HOME/.pki/nssdb -V -n "<server cert>" -u V   # server auth
```

Chrome reads the database at startup, so quit it completely and reopen.

### Setting the address on the TV

The TV app is tv-material, which ignores `input tap`: navigate with `KEYCODE_DPAD_*` +
`KEYCODE_DPAD_CENTER` and read the screen with `adb exec-out screencap -p`, since `uiautomator`
exposes no focused node for this Compose UI. **Settings → Connection → Enter address** opens the
Fire TV system IME, which *does* accept taps — type with `adb shell input text` and then tap
"Avançar"/"Next" **by its bounds**. Do not send `KEYCODE_ENTER`: it presses whichever on-screen
key currently has focus and appends a stray character.

Entering an address on the TV **replaces** the server list rather than adding to it, so the
tailnet entry is lost. Re-enter it by hand if you want the fallback there.

### WebViews need the CA declared, not just trusted in code

Visualizations and memory pages render in a `WebView`, which has **its own network stack** and
consults the system trust store — `TrustStore`/`ArchieTrust` do not apply to it at all. Three
separate things are required, and the first one is the only one that covers a whole page:

1. **`network_security_config` must declare the CA.** This is the only mechanism WebView honours
   for *subresources*. `onReceivedSslError` + `proceed()` governs the **main frame only**: a page
   will load its HTML and JavaScript and then fail every image, font and fetch it makes with
   `ERR_CERT_AUTHORITY_INVALID`. Both `:app-main` and `:app-tv` declare it:

   ```xml
   <trust-anchors>
       <certificates src="system" />
       <certificates src="@raw/archie_ca" />
   </trust-anchors>
   ```

2. **`onReceivedClientCertRequest` must answer with the device identity**, or the WebView declines
   by default and the handshake fails against `require_and_verify`
   (`ERR_BAD_SSL_CLIENT_AUTH_CERT`). Match on the **request's own host and port** — during a
   certificate request `WebView.getUrl()` is often null or still the previous page, and matching
   on it declines the very request you meant to answer, with the same error string.

3. **Check every delegating `WebViewClient`.** `TvWebViewClient` forwards callbacks one at a time;
   anything added to `ArchieWebViewClient` and not forwarded there silently gets
   `WebViewClient`'s default, which for a certificate request is `cancel()`.

`WebTrust.allowsCertificate` still accepts a leaf signed by the CA, which covers the main frame
and keeps the existing TOFU pin path working. It is not sufficient on its own.

### Trust order

`TrustStore` tries system trust, then Archie's CA, then the existing TOFU pin. Purely additive —
a publicly valid certificate still validates the normal way. They live in the private context repo.

> Addresses are written as placeholders here because this repository is public. The real public
> IP, tailnet address and instance name for Rodrigo's deployment are in the private note
> `deployment/archie_cloud_server.md`, and in the `/server-management` skill.

## See also

- [cloud-server](cloud-server.md) — the box, the tailnet door, what runs on it
- [topology](topology.md) — laptop and server
- [context-sync](context-sync.md) — how `context/`, including the CA, reaches the laptop

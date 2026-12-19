# ADR-013 — The browser is the client

- **Status**: Accepted (2026-12-12)
- **Date**: 2026-12-12
- **Depends on**: [ADR-009](ADR-009-core-modules-and-sdk.md)

## Context

A user must be able to use their instance from a laptop, a desktop and a phone **without
installing anything**: no Skyloft app, no APK, no CLI, no Node.js, no Python. Everything
runs on the server; the device only needs a browser.

v1 planned an installable Android app. That is now rejected: an APK means a build
pipeline, a signing key, a store or side-loading, manual updates and one more codebase to
keep in sync with the web UI — for a feature set a browser already provides.

## Decision

### 1. One client: a modern browser

The core serves a single-page application from the same origin as the API. No CORS, no
separate front-end host, no version skew between UI and API.

- Phone, laptop, desktop, tablet: same URL, same build.
- Nothing is installed on the device beyond the browser.
- The server does every privileged operation: WoL, SSH, Docker, files, AI calls, git.

### 2. Installable app replaced by a PWA

A web app manifest plus a service worker give an icon, a fullscreen window and a cached
shell, without a store:

| Need | Browser mechanism |
|---|---|
| Icon, splash, fullscreen | PWA manifest |
| Works with a flaky network | service worker cache of the shell |
| Push notifications | Web Push (iOS 16.4+, Android, desktop) |
| Microphone (voice chat) | `getUserMedia` |
| Text-to-speech | Web Speech API (device voices) |
| Code editor, terminal | xterm.js / CodeMirror, server-side PTY |
| File upload/download | standard browser APIs |

### 3. HTTPS is mandatory, not optional

Microphone, passkeys (WebAuthn), Web Push and service workers all require a **secure
context**. The deployment therefore needs one of:

- Tailscale `serve` (HTTPS on the tailnet, no domain, no certificate to manage);
- a domain with a reverse proxy and a DNS-01 certificate;
- a tunnel (Cloudflare or equivalent) that terminates TLS.

Plain `http://192.168.x.x` is supported only for a first local check, and `doctor`
reports which features are unavailable there.

### 4. Stable hostname is part of the contract

Passkeys are bound to a relying-party ID (the domain). Changing the domain later
invalidates every passkey. `skyloft init` must therefore ask for the final hostname once
and warn when it changes.

## Consequences

- No offline-first product: if the server is down, the dashboard is down. The PWA caches
  the shell and shows an offline banner, nothing more.
- The UI bundle is on the critical path of a phone on mobile data: it stays small, code
  split per tab, cached after first load.
- Hardware access (USB, serial, raw sockets, UDP broadcast) is impossible from a page.
  Anything that needs it runs on the server; the browser only displays the result. Wake-on-
  LAN is the canonical example: the phone asks the server, the server sends the packet.
- Every feature must be reachable without a keyboard: phone layout first, not a desktop
  layout squeezed.
- A CLI on a laptop stays *optional*, for administration, never required to use the
  product.

## Exceptions: what still needs something local

Honest list, so nobody is surprised later:

| Case | Why | Mitigation |
|---|---|---|
| Reaching a server that is not publicly exposed | the network path itself | Tailscale or WireGuard client on that device, or a tunnel |
| Game streaming (Parsec, Moonlight) | GPU encode/decode requires a native client | out of scope for Skyloft; a separate product |
| Always-listening voice assistant (wake word, over the lock screen) | needs a background native process | companion app outside Skyloft (decided 2026-12-19); its server side lives in `agents` and `voice` |
| Controlling an Android phone over ADB | needs a daemon or wireless debugging on the device | device setting, not a Skyloft client |
| Kernel-level, USB or serial work | browsers cannot | server-side agent |

The first row is the only one most users will hit: **no app to install, but a network
client may still be needed** if the instance is not public. That is a network choice, not
a Skyloft install.

## Alternatives rejected

| Alternative | Why rejected |
|---|---|
| Android APK / React Native | second codebase, store or side-loading, update lag; the browser already does it |
| Electron desktop app | ships a browser inside a browser; no capability the web lacks |
| Native clients per OS | three clients to maintain for zero user benefit |
| CLI-only | unusable on a phone |
| Offline-first PWA | the product is a server; a disconnected dashboard would show stale data as truth |

## Follow-ups

- M1b: SPA served by the core, same origin, code-split per tab, installable manifest.
- M3: `doctor` reports secure-context status and which features are degraded.
- P11: passkeys require the final hostname to be fixed before enrollment.

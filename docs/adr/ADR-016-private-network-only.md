# ADR-016 — Private network only

- **Status**: Accepted (2026-12-29)
- **Date**: 2026-12-29
- **Depends on**: [ADR-011](ADR-011-distribution-and-security.md),
  [ADR-012](ADR-012-identity-and-authorization.md)

## Context

The default mode has no login: whoever reaches the core is its owner. Yet `skyloft init`
opened ports 80 and 443 for a public certificate, and the threat model only *accepted* the
risk of an untrusted network. The owner's decision is simple: an instance is never public.
It lives on a company network, a home network or a VPN (Tailscale, WireGuard).

## Decision

1. **The operator names a private address.** `[server] listen` is loopback by default, or a
   LAN or VPN address of the machine. A public address, a name or "every interface" is
   refused by `init` and `start`.
2. **A name that leads to a public address stops `start`**, and is an error in `doctor`.
3. **The core refuses the Internet by itself**, whatever the network in front does: public
   visitor addresses (seen directly or through a proxy's `X-Forwarded-For`), host names that
   are not its own (DNS rebinding), and changes or sockets asked by another site.
4. **No opt-out.** `[public]` routes of modules skip the login, not these checks: a share
   link works for people on the private network.
5. **HTTPS without a public authority**: `tailscale serve` on the host, or
   `proxy = "caddy"`, which signs with its own authority.

## Consequences

- Webhooks from Internet services cannot reach an instance; a module polls instead.
- Public features of v1 (the gateway's public APIs, links for people outside) do not carry
  over as they are. A module may only offer them inside the private network.
- One DNS name per instance, plus addresses, names without a dot and private suffixes
  (`.lan`, `.local`, `.internal`, `.ts.net`…).
- A network that uses public addresses internally, or devices reaching the core over IPv6
  with a global address, are refused: use the IPv4 or VPN address.

## Limits

- A router that rewrites visitors' addresses to its own hides them from the third point; the
  first two still hold, and forwarding a port to the machine remains a deliberate act.
- Everybody on the private network is owner until the `accounts` module exists. On a company
  network, restrict access with the VPN's or firewall's rules.

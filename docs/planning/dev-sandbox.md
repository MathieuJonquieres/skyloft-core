# Development sandbox

How to run and test Skyloft-Public without touching the private instance, the tailnet or any
real machine. Three levels; use level 1 now, level 2 before the first module that talks to
devices.

The rule behind all three: **the public instance is a separate world**. Different state,
different ports, different secrets, no route to the private one.

## Level 1 — local process (default)

```sh
uv run python scripts/dev_instance.py          # http://127.0.0.1:8765
```

The script enforces the sandbox instead of trusting discipline:

| Guard | Behavior |
|---|---|
| Bind address | hardcoded `127.0.0.1`; no option to expose it |
| Port | 8765 by default, refused if already in use |
| `SKYLOFT_HOME` | must resolve **inside the repository**, to `.dev/` |
| State | `.dev/state/`, gitignored |
| Modules | `<repo>/modules`, source only |
| Docker | not used |
| Tailscale | not used, no command run |

What it does **not** do: install a service, write outside the repo, open a firewall port,
join the tailnet, or read the private instance's data.

Isolation is also a feature: `127.0.0.1` cannot be reached from your phone or another
machine. That is intentional for now.

Reset is `rm -rf .dev` (or delete the folder in Explorer). Nothing else was created.

```sh
# Same thing, manually, if you prefer to see every variable:
$env:SKYLOFT_HOME="$PWD\.dev"
$env:SKYLOFT_MODULES_DIR="$PWD\modules"
$env:SKYLOFT_STATE_DIR="$PWD\.dev\state"
uv run skyloft serve --host 127.0.0.1 --port 8765
```

## Level 2 — dedicated VM (before P20-01 `devices`)

Use a VM for any work that installs packages, runs containers, opens sockets or simulates
machines. VMware is already on the laptop.

- Network: **host-only** or NAT. Never bridged. Never join it to the tailnet.
- Snapshot before the session, rollback after: the VM is disposable by construction.
- Clone the repo inside the VM and run level 1 there. The host keeps only the git history.
- Fake machines live in the same host-only network with documentation addresses
  (`192.0.2.0/24`, TEST-NET-1) or a scratch container. Never a real address.
- No credential from the private instance enters the VM: no SSH key, no restic password,
  no PAT, no `secrets.key`.

## Level 3 — separate machine

A spare laptop or an old PC is the strongest boundary: a different kernel, a different
disk, no shared Docker daemon. Same rules as level 2: isolated network, no tailnet, no
private credentials.

## What is never shared

| Resource | Public instance | Private instance |
|---|---|---|
| Network | loopback only | LAN / tailnet / public |
| State | `<repo>/.dev/state` | its own `/var/lib/...` |
| Encryption key | `.dev/state/secrets.key` (dummy) | its own key |
| SSH keys | none, or throwaway | real keys |
| Backups | `.dev/backups`, separate repository | its own bucket/repository |
| Hostname | `localhost` | its real domain or MagicDNS name |
| Ports | 8765 | 80 / 443 / 8000, whichever it uses |
| Docker | not used yet; later separate project name | its own Compose project |

Two rules that prevent the worst accidents:

1. **Never copy a `.env`, a `secrets.key`, a `skyloft.lock` or a `machines.toml` from the
   private instance.** Start from the examples in `specs/examples/`.
2. **Never let both instances use the same restic repository or bucket.** Two writers on
   one repository is how backups get corrupted. Separate path, separate password.

## Verify, without touching anything

```powershell
# Only the sandbox port is listening, on loopback
Get-NetTCPConnection -LocalPort 8765 -State Listen |
  Select-Object LocalAddress, LocalPort, OwningProcess

# Nothing outside the repo was written by the dev run
git status --short

# The instance's own view
curl http://127.0.0.1:8765/api/system/info
```

Read-only checks. No tailnet query, no scan of the private network.

## When a task seems to need a real device

Stop and ask. Legitimate needs are served by fixtures first:

- a fake inventory for `devices.inventory`;
- a scratch container on the host-only network for SSH or WoL;
- a recorded payload for a provider contract.

A real IP, a real hostname or a real key in a test is a bug, not a shortcut.

## Before P20-01, the gates

- [ ] `scripts/dev_instance.py` runs and stops without residue outside `.dev/`.
- [ ] A second checkout on the same machine can run its own `.dev/` at another port.
- [ ] The VM snapshot is taken before installing anything.
- [ ] The private instance's ports, state paths and secrets are written down (outside the
      repo) so a collision is obvious.
- [ ] `AGENTS.md` still says no deployment and no device access.

# Environments: the VM is the server

Decision: the public instance runs on **a dedicated Linux VM**, never on the laptop's host
OS and never on the private server. The host keeps the code and the browser; the VM runs
everything else.

Why: any change to a running server can break the machine hosting it. A VM makes that
machine disposable — snapshot before, roll back after — and it is also the only honest
target, since the product ships on Linux (systemd, file modes, process supervision, PTY,
Docker). Windows can host the source and the tests, not the server.

## Topology

```text
laptop (Windows)                                  VM (Debian 13)
┌──────────────────────────────────┐              ┌──────────────────────────────┐
│ C:\...\skyloft-core            │  git push    │ /srv/skyloft.git  (bare)     │
│   source of truth, tests, git    │ ───────────► │ /srv/skyloft      (checkout) │
│                                  │  ssh 22      │   .venv, state/, modules/    │
│ browser ─────────────────────────┼──────────────┼─► core on :8000              │
│   192.0.2.1 (VMnet1)         │   VMnet1     │   192.0.2.x              │
│                                  │  host-only   │                              │
│                                  │              │ VMnet8 NAT ──► internet      │
└──────────────────────────────────┘              └──────────────────────────────┘
        │                                                    │
        │ never                                               │ never
        ▼                                                    ▼
  private instance  ─────────────────────────────►  private machines / tailnet
```

- **One-way in.** The VM never initiates anything toward the host or the private network.
  The host pushes; the VM serves.
- **Two adapters.** VMnet1 host-only is how the laptop's browser reaches the server.
  VMnet8 (NAT) is outbound only, for `apt`, `uv`, `npm`. **Never bridged** — a bridged
  adapter puts the VM on the LAN next to the real machines.
- **No port forwarding, no tailnet.** From a phone or another machine the server is
  invisible. That is deliberate; testing the PWA from a phone is a later, explicit change.

## What runs where

| | Host (Windows) | VM (Linux) |
|---|---|---|
| Source code, git history | ✅ | copy, for running |
| `pytest`, `ruff` | ✅ | also fine |
| The instance you actually use | ❌ | ✅ |
| State, SQLite, secrets | ❌ | ✅ `/srv/skyloft/state` |
| `/tmp` sandbox runner | ✅ throwaway only | — |
| Docker, systemd | ❌ never | ✅ from P08-07 |
| Model endpoint | ✅ already running | client only |

The host may run `scripts/dev_instance.py` for a five-second smoke check; that instance is
throwaway and is never the source of truth for state.

## VM specification


| Setting | Value | Note |
|---|---|---|
| Guest | Debian 13 (trixie), no desktop | ships Python 3.13; Debian 12 works too, `uv` fetches 3.13 |
| vCPU | 4 | |
| RAM | 4 GB (6 GB if a model runs inside) | host has 15.6 GB |
| Disk | 24 GB, thin | free space on C: is the tightest resource |
| Adapters | VMnet1 host-only + VMnet8 NAT | never bridged |
| Hostname | `skyloft-dev` | |
| User | `skyloft` | password login off, SSH key only |

Disk is the constraint: a desktop-free Debian plus `uv`, Python 3.13 and the venv is roughly
4–7 GB. One snapshot adds a few GB, not a copy. If another physical disk exists, put the VM
there; 33.5 GB is workable but leaves little margin.

Known risk, to settle at **P08-07**: with VBS/Hyper-V active, VMware runs in the Windows
Hypervisor Platform mode and nested virtualization (Docker inside the VM) may be
unavailable. Fallbacks, in order: enable nested virtualization in the VM's settings; run
the container runtime on a spare machine; validate Compose in CI on a Linux runner. This is
recorded now so it is not discovered mid-milestone.

The checkout may also live on a Linux machine that serves something else. The rule does not
change: there, edit and run the tests; the core and its containers run in the VM.

## One-time setup (host, about ten minutes)

1. Download `debian-13.2.0-amd64-netinst.iso` (or the current 13.x point release, ~700 MB).
2. New VM → ISO → 4 vCPU / 4096 MB / 24 GB thin → name `skyloft-dev`.
3. Network: add **VMnet1 (host-only)**, then **VMnet8 (NAT)**. Remove any bridged adapter.
4. Install: hostname `skyloft-dev`, user `skyloft`, and in **Software selection** keep
   **SSH server** and **standard system utilities**, drop every desktop task.
   Two Debian traps, both handled by the bootstrap but better avoided:
   - if you **set a root password**, the installer does not add `skyloft` to `sudo` and
     does not install `sudo` at all — leave the root password empty, or plan to reach the
     machine with `su -` for this one step;
   - Debian never copies an SSH key, so the first `ssh` will ask for the account password.
5. Note the VMnet1 address after boot: `ip -4 addr show` → `192.0.2.x`.
6. Accept the host key and install the key once, so later `ssh` calls are key-only:

   ```powershell
   ssh-copy-id skyloft@192.0.2.x        # asks the password one last time
   ssh skyloft@192.0.2.x 'hostname'     # must answer without a password
   ```

   Then add the alias on the host:

   ```text
   Host skyloft-dev
       HostName 192.0.2.x
       User skyloft
       IdentityFile ~/.ssh/id_ed25519
   ```

7. Snapshot in VMware: **"pristine-install"**.
8. Copy the bootstrap and run it as root:

   ```powershell
   scp scripts/vm/bootstrap.sh skyloft-dev:/tmp/
   ssh skyloft-dev 'sudo bash /tmp/bootstrap.sh'    # or: su -c 'bash /tmp/bootstrap.sh'
   ```

   It installs `sudo` and adds `skyloft` to the `sudo` group if the installer did not, so
   either path works. Debian 13 already ships Python 3.13, which is the project's floor; on
   Debian 12 `uv` downloads a managed 3.13 on the first `uv sync`.

Then, from the host, the first deploy:

```powershell
git remote add vm skyloft-dev:/srv/skyloft.git
git push vm main
```

From that point the loop is one command: `scripts/vm/deploy.ps1`.

## Daily loop

```powershell
# on the host, after any change
uv run pytest ; uv run ruff check .
git commit -am "exec(Pxx-yy): ..."
.\scripts\vm\deploy.ps1          # push, sync deps, restart, health check
```

`deploy.ps1` refuses to run if SSH does not answer, prints every command it executes, and
ends on `GET /api/health`. The browser then shows the running server at
`http://192.0.2.x:8000`.

Why git and not a shared folder: a VMware shared folder does not preserve the executable
bit reliably, breaks `inotify` (so no reload), is slow for `uv sync`, and **SQLite in WAL
mode on a network filesystem risks corruption**. The state database must live on the VM's
own disk. Git is also what makes the deploy reproducible and reversible.

## Prove the deployment (once, then before a release)

One command in the VM does what an operator does, against a real Docker: build, `init`,
`start`, `doctor`, install a container module, stop and start it, snapshot, update from the
shell, and roll back from a release that never starts. Snapshot the VM first.

```sh
sudo apt-get update && sudo apt-get install -y docker.io docker-cli docker-compose
sudo usermod -aG docker "$USER"            # then log out and back in
cd /srv/skyloft
~/.local/bin/uv run --extra dev python scripts/prove_deployment.py --this-machine-is-disposable
```

It takes a few minutes and ends on `ok`, or on the step that failed with the logs. It uses
port 8123 and its own temporary root, removes what it created, and refuses a machine that
already has containers. The same run is available in CI (**Run workflow** on `ci`).

## The model endpoint: the one exception

The user runs a model; the public instance may call it for tests.

- Allowed: the VM calling the **inference API only**, on the host's host-only address
  (`http://192.0.2.1:<port>`), from `ai.*` / `voice.*` code and fixtures.
- Requires: the model server listening on the VMnet1 host address, not `0.0.0.0` on the
  LAN. Windows firewall rule limited to `192.0.2.0/24`.
- Forbidden: any other host service, any file share, any credential, any shell.
- If the endpoint is unreachable, those tests **skip with a reason** — they never fail the
  suite for a missing model.

## Snapshots and rollback

| When | Action |
|---|---|
| Before installing Docker or a new Debian package set | snapshot |
| Before `P08-03` install/uninstall work | snapshot |
| Before any migration test | snapshot |
| Something looks wrong | roll back, do not debug a dirty VM |
| Weekly, or after a green milestone | delete old snapshots |

Rollback is cheap and total: it restores code, state and packages together. That is the
whole point of a VM instead of a "careful" host install.

## Never shared

| Resource | Public | Private |
|---|---|---|
| Network | VMnet1 + VMnet8 NAT | LAN / tailnet / public |
| State | `/srv/skyloft/state` | its own path |
| Encryption key | VM's own `state/secrets.key` | its own |
| SSH keys | one key, VM only | real keys, never copied |
| Backups | VM-local, separate repository | its own bucket |
| Hostname | `skyloft-dev` | real domain or MagicDNS |
| Docker | project `skyloft`, own volumes | its own |
| Model endpoint | API only | full |

Two rules that prevent the worst accidents:

1. **Never copy** a `.env`, `secrets.key`, `skyloft.lock` or `machines.toml` from the
   private instance. Start from the examples in `specs/examples/`.
2. **Never share a restic repository or bucket** between the two instances. Two writers on
   one repository is how backups get corrupted.

## Read-only checks

```powershell
# the VM answers only on the host-only network, and the core is up
curl http://192.0.2.x:8000/api/health
ssh skyloft-dev 'ss -ltnp'          # 8000 on VMnet1, ssh on 22, nothing else

# nothing from this work is listening on the laptop's LAN address
Get-NetTCPConnection -State Listen | Where-Object LocalPort -in 8000,8765
```

## Gates

- [ ] VM installed, two adapters, no bridged adapter, key-only SSH.
- [ ] `pristine-install` snapshot taken.
- [ ] `bootstrap.sh` run; `uv run skyloft modules` shows `ok hello` in the VM.
- [ ] `git push vm main` deploys; `http://192.0.2.x:8000/api/health` returns ok.
- [ ] The laptop's firewall shows no listener on 8000 or 8765.
- [ ] The VM cannot reach the private instance or the tailnet (test: `curl` its name,
      expect failure).
- [ ] Model endpoint reachable from the VM, and *only* that port.

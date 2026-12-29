# Environments: the VM is the server

Decision: a development instance runs on **a dedicated Linux VM**, never on the machine that
holds the checkout and never on a server that does something else. The checkout machine keeps
the code, the tests and the browser; the VM runs the core, Docker and the containers.

Why: a change to a running server can break the machine hosting it. A VM is disposable:
snapshot before, roll back after. It is also the honest target, since the product ships on
Linux (systemd, file modes, Docker).

## What runs where

| | Checkout machine | VM |
|---|---|---|
| Source code, git history | yes | a copy, to run |
| `pytest`, `ruff` | yes | fine too |
| The core, its state and secrets | never | `/srv/skyloft` |
| `scripts/dev_instance.py` | throwaway smoke check | no use |
| Docker and `skyloft start` | never | yes |

- **One way in.** The checkout machine pushes; the VM never starts a connection to it, nor to
  a private instance or its network.
- **Private.** Reach the VM through a host-only network or a forwarded SSH port. No bridged
  adapter, no port open to a network that is not yours.
- **git, never a shared folder.** A share loses the executable bit and `inotify`, and SQLite
  in WAL mode over a network filesystem risks corruption.

## The VM

Debian 13 without a desktop, 4 vCPU, 4 GB of memory, 20 GB of disk or more, any hypervisor.
Host name `skyloft-dev`, user `skyloft`, SSH by key only. Keep **SSH server** and **standard
system utilities** in the installer. If you set a root password, Debian does not install
`sudo`; the bootstrap does.

Give the SSH address an alias on the checkout machine, then provision:

```sh
scp scripts/vm/bootstrap.sh skyloft-dev:/tmp/
ssh skyloft-dev 'sudo bash /tmp/bootstrap.sh'     # bare repository, checkout, systemd unit
git remote add vm skyloft-dev:/srv/skyloft.git
```

Take a snapshot before and after.

## Daily loop

```sh
uv run pytest && uv run ruff check .
git push vm main
ssh skyloft-dev 'cd /srv/skyloft && ~/.local/bin/uv sync --extra dev && sudo systemctl restart skyloft'
```

From Windows, `scripts/vm/deploy.ps1` does the last two steps and checks the health.

## Prove the deployment (before a release)

One command in the VM does what an operator does, against a real Docker: build, `init`,
`start`, `doctor`, install a container module, stop and start it, snapshot, update from the
shell, and roll back from a release that never starts. Snapshot the VM first.

```sh
sudo apt-get update && sudo apt-get install -y docker.io docker-cli docker-compose
sudo usermod -aG docker "$USER"            # then restart the VM
cd /srv/skyloft
~/.local/bin/uv run --extra dev python scripts/prove_deployment.py --this-machine-is-disposable
```

It takes a few minutes and ends on `ok`, or on the step that failed with the logs. It uses
port 8123 and its own temporary root, removes what it created, and refuses a machine that
already has containers. The same run is available in CI (**Run workflow** on `ci`).

## Snapshots

Take one before installing packages, before testing migrations or installs, and after a green
milestone. If something looks wrong, roll back instead of debugging a dirty VM.

## Never shared with another instance

State, `secrets.key`, `.env`, `skyloft.lock`, `machines.toml`, SSH keys and the backup
repository. Two writers on one backup repository corrupt it.

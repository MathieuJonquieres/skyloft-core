# Upgrading and rolling back the core

An upgrade that cannot be undone is a one-way door. Skyloft keeps the door open: before a
new version migrates an existing database, it archives the whole state.

## Upgrade

| Installed with | Upgrade | Roll back |
|---|---|---|
| `install.sh` | `skyloft update` in the instance's directory, or the system page ([details](deploy.md#updating-the-core)) | automatic when the new core is not healthy |
| `install.sh`, to follow a clone (ARM, development) | `git pull && ./install.sh` | `git checkout v<previous>`, `./install.sh`, then restore as below if the schema moved |
| `systemd`, without Docker | the commands below | the commands of the next section |

```sh
skyloft backup now                 # optional: the core does it anyway when the schema moves
systemctl stop skyloft
uv tool upgrade skyloft            # or install the release you want
systemctl start skyloft            # migrates; a pre-upgrade snapshot is taken first
skyloft doctor                     # exit 0: transport, schema current, lockfile in sync
```

`skyloft backup list` shows the archive as `(pre-upgrade 0010→0011)`. Installed modules
are untouched: their code, databases and settings stay as they were. A module whose SDK
range excludes the new core is marked `failed` with a hint; the core keeps serving.

## Roll back

The previous version refuses a database it does not know:

```text
state/core.db: database is at schema version 0011, this code knows up to 0010
  hint: upgrade Skyloft, or restore a backup taken with this version
```

and `skyloft doctor` reports the same as an error. To go back:

```sh
systemctl stop skyloft
uv tool install "skyloft==<previous version>"
skyloft backup list                # pick the snapshot marked pre-upgrade
skyloft restore <snapshot id>      # the replaced state is kept next to it
systemctl start skyloft
skyloft doctor
```

Anything written between the upgrade and the rollback is in the replaced state directory
(`state.pre-restore-<time>`), not in the restored one.

On an instance deployed with `skyloft start`, stop it with `skyloft stop` and
start it with `skyloft start`: container modules then get the restored state too.

A release without a schema change needs no restore: reinstalling the previous version is
enough. Module updates have their own rollback: `skyloft module rollback <id>`.

## What proves it

`tests/test_upgrade.py` runs both directions on every CI build. It builds an instance on
N, with a module that has data, a secret and settings. The instance boots on N+1 (N plus
a migration) with everything intact and `doctor` clean. N then refuses that database, the
snapshot is restored, and the instance boots on N again, intact.

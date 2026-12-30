# The `skyloft` command

Run `skyloft --help`, or `skyloft <command> --help`, for every option. This page lists
the commands, the read commands that take `--json`, completion and the exit codes.

## Commands

| Command | What it does |
|---|---|
| `skyloft init [--listen <address>] [--hostname <name>]` | Write a deployment root (`skyloft.toml`); private addresses only, see deploy.md. Asks at a terminal the first time; `--no-ask` never does. |
| `skyloft start [--dry-run]` | Start the instance or apply what changed: preflight, generate Compose, pull, health gate. |
| `skyloft stop`, `skyloft restart` | Stop the core and its modules; containers and data stay. `restart` checks first that it can start again. |
| `skyloft uninstall [--purge]` | Remove the containers and generated files; the data stays. `--purge` deletes it too, after you type the instance name. Backups always stay. |
| `skyloft logs [-f] [--tail N] [--all]` | What the core wrote; `--all` adds Caddy and the modules' containers. |
| `skyloft status [--json]` | Running or not, address, version, containers, what `start` would apply. |
| `skyloft update [VERSION] [--yes]` | The latest release by default, after a question: snapshot, new image, health gate, then the command itself; rolls back on failure. |
| `skyloft serve [--host] [--port]` | Run the core alone, without Docker. `--reload` only with `SKYLOFT_DEV=1`. |
| `skyloft doctor [--url] [--json]` | Check the instance and its host, one line per check. |
| `skyloft module list [--json]` | Discovered modules, state and errors. |
| `skyloft module info <id> [--json]` | One module: state, health, manifest, lock entry, state size. |
| `skyloft module audit <id> [--since] [--action] [--json]` | One module's audit log. |
| `skyloft module start/stop/logs <id>` | A container module's containers only; the core keeps running. |
| `skyloft module install A B…` | Ids and `.tar.gz` files, each once, with everything they require: all of it, or nothing. `--yes` accepts the required ones without asking; `--dry-run`, `--trust`, `--version`. |
| `skyloft module uninstall A B…` | In any order; refused while another module requires one of them. `--purge` deletes their data. |
| `skyloft module update/rollback A` | Transactions; `--dry-run`, `--trust`. |
| `skyloft module new/lint/keygen/pack/verify` | Author and check modules; `lint` and `verify` take `--json`. |
| `skyloft secret set/list/rm/rotate-key` | Encrypted secrets; `list --json`. Values are never printed. |
| `skyloft backup now/list/verify`, `skyloft restore` | Snapshots; `list --json`. |
| `skyloft lock [--check] [--json]` | Record or check `skyloft.lock`. |
| `skyloft trust add/list` | Signing keys; `list --json`. |
| `skyloft registry publish` | Add an artifact to a static registry. |
| `skyloft gc [--dry-run]` | Collect orphaned blobs and old jobs. |
| `skyloft version [--json]` | Core, SDK and module API versions. |

## Read commands and `--json`

Every command that only reads takes `--json` and prints one JSON document on stdout:
`status`, `doctor`, `module list`, `module info`, `module audit`, `module lint`, `module verify`,
`secret list`, `backup list`, `lock --check`, `trust list`, `version`. Messages for
humans go to stderr, so `skyloft module list --json | jq` always parses.

## Completion

```sh
skyloft --install-completion        # bash, zsh, fish or PowerShell, detected
skyloft --show-completion bash      # print the script instead
```

## Exit codes

Stable from 1.0 (`skyloft/exit_codes.py`):

| Code | Name | Meaning |
|---|---|---|
| 0 | `OK` | Done. |
| 1 | `FAILED` | The command ran and refused or failed: verification, drift, a declined prompt. |
| 2 | `USAGE` | Wrong arguments: a bad option value, an unknown snapshot, an empty secret. |
| 3 | `CORE_RUNNING` | The command needs the core stopped: `restore`, `secret rotate-key`. |

`skyloft status` exits 0 when the instance runs and 1 in every other state (`degraded`,
`stopped`, `not started`, `unknown`). `skyloft doctor` exits with the worst check: 0 clean,
1 warnings, 2 errors.

## Doctor checks

`transport` (HTTPS and forwarded headers), `port` (free or taken by another program),
`clock`, `schema`, `secrets` (expiry), `lockfile` (drift), `services` (when
`machines.toml` exists), `permissions` (state private, key `600`), `disk`, `backup`
(age of the latest snapshot), `modules` (each failed module with one sentence and the
command that fixes it), and once `skyloft start` deployed the root: `docker`, `compose`
(every container running and not unhealthy), `deployment` (nothing left to apply) and
`exposure` (the hostname does not lead to the Internet).

"""Command line entry point: ``skyloft``.

Every read command takes ``--json``; exit codes are :class:`skyloft.exit_codes.ExitCode`
(see docs/guides/cli.md). ``skyloft --install-completion`` sets up shell completion.
"""

from __future__ import annotations

import sys
from pathlib import Path

import typer

from skyloft import __version__
from skyloft.core.errors import SkyloftError
from skyloft.exit_codes import ExitCode

app = typer.Typer(
    add_completion=True,
    no_args_is_help=True,
    help="Skyloft core: serve an instance and inspect its modules.",
)


def _migrate_or_exit(settings) -> None:
    """Run core migrations up front so a failure prints a diagnostic, not a traceback."""
    from skyloft.core.db import migrate_core
    from skyloft.core.upgrade import snapshot_before_upgrade

    try:
        snap = snapshot_before_upgrade(settings.state_root, settings.backup_root)
        if snap is not None:
            typer.echo(f"core upgrade: state archived to {snap.path} first", err=True)
        migrate_core(settings.state_root)
    except SkyloftError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(ExitCode.FAILED) from None


def _root(directory: Path | None) -> Path:
    """``--dir``, else SKYLOFT_HOME, else the deployment root around the current directory."""
    from skyloft.config import Settings

    return (directory or Settings().home).resolve()


def _echo_json(data: object) -> None:
    import json

    typer.echo(json.dumps(data, indent=2, default=str))


ANY = ("0.0.0.0", "::")  # in the container, or a VM: the core still refuses public visitors
JsonOption = typer.Option(False, "--json", help="Machine-readable output")
# How long a stop waits for the answers being sent; docker stop would kill after 10 s.
GRACEFUL_STOP_S = 3


@app.command("doctor", rich_help_panel="Instance")
def doctor(
    url: str | None = typer.Option(
        None, "--url", help="Address the browser uses (default: http://host:port)"
    ),
    as_json: bool = JsonOption,
) -> None:
    """Check the instance and its host. Exit 0 clean, 1 warnings, 2 errors."""
    from skyloft.config import Settings
    from skyloft.core.doctor import run

    settings = Settings()
    if url is None:
        url = f"http://{settings.host}:{settings.port}"

    def loaded() -> list[dict[str, object]]:
        from skyloft.app import create_app

        return [m.to_dict() for m in create_app(settings).state.skyloft.registry.all()]

    checks, code = run(
        url,
        state_root=settings.state_root,
        lock_path=settings.lock_path,
        modules_root=settings.modules_root,
        host=(settings.host, settings.port),
        backup_root=settings.backup_root,
        modules=loaded if settings.modules_root.is_dir() else None,
        deployment=settings.home,
    )
    if as_json:
        _echo_json({"exit_code": code, "checks": [check.to_dict() for check in checks]})
    else:
        for check in checks:
            typer.echo(check.render())
    raise typer.Exit(code)


@app.command("init", rich_help_panel="Instance")
def init_command(
    listen: str | None = typer.Option(
        None, "--listen", help="Private address to answer on: LAN, VPN (default: 127.0.0.1)"
    ),
    hostname: str | None = typer.Option(
        None, "--hostname", help="Name the browser uses, if it has one (default: the address)"
    ),
    name: str = typer.Option("home", "--name", help="Instance name, kebab-case"),
    port: int = typer.Option(8000, "--port", help="Port of the core"),
    proxy: str = typer.Option("none", "--proxy", help="none, or caddy (HTTPS, own certificate)"),
    backups: str = typer.Option("backups", "--backups", help="Local backup target"),
    cache: str | None = typer.Option(None, "--cache", help="Disk for what can be rebuilt"),
    image: str | None = typer.Option(None, "--image", help="Core image (default: this release)"),
    ask: bool | None = typer.Option(
        None, "--ask/--no-ask", help="Ask the questions (default: at a terminal, the first time)"
    ),
    change_hostname: bool = typer.Option(
        False, "--change-hostname", help="Accept a new hostname (signs passkeys out)"
    ),
    directory: Path = typer.Option(Path("."), "--dir", help="Deployment root"),
) -> None:
    """Create a deployment root: skyloft.toml, machines.toml, modules/, state/."""
    import sys

    from skyloft.deploy import CONFIG, LOOPBACK, init_instance, system_runner

    after: list[str] = []
    if ask is None:
        given = listen is not None or hostname is not None
        ask = sys.stdin.isatty() and not given and not (directory / CONFIG).exists()
    if ask:
        from skyloft import questions

        answers = questions.ask(questions.private_networks(system_runner), port)
        listen, hostname, proxy = answers.listen, answers.hostname, answers.proxy
        backups, after = answers.backups, answers.after
    listen = listen or LOOPBACK

    try:
        report = init_instance(
            directory, name=name, hostname=hostname, port=port, proxy=proxy, listen=listen,
            backups=backups, cache=cache, change_hostname=change_hostname,
            image=image,
        )  # fmt: skip
    except SkyloftError as exc:
        raise _fail(exc, ExitCode.USAGE) from None
    for item in report.written:
        typer.echo(f"wrote {item}")
    for item in report.kept:
        typer.echo(f"kept  {item}")
    for warning in report.warnings:
        typer.echo(f"warning: {warning}", err=True)
    go = "" if directory.resolve() == Path.cwd() else f"cd {directory} && "
    typer.echo(f"  next: {go}skyloft start   (any skyloft command works from there)")
    for command in after:
        typer.echo(f"  then: {command}")


@app.command("start", rich_help_panel="Instance")
def start_command(
    dry_run: bool = typer.Option(False, "--dry-run", help="Print the plan, change nothing"),
    directory: Path | None = typer.Option(
        None, "--dir", help="Deployment root (default: found from the current directory)"
    ),
    gate: float = typer.Option(120.0, "--gate", help="Seconds to wait for a healthy core"),
) -> None:
    """Start the instance, or apply what changed. Safe to run again."""
    from skyloft.deploy import start_instance

    try:
        report = start_instance(_root(directory), dry_run=dry_run, gate_seconds=gate)
    except SkyloftError as exc:
        raise _fail(exc) from None
    for step in report.steps:
        typer.echo(step)
    if report.dry_run:
        typer.echo("dry run: nothing written or started")
        return
    typer.echo(f"Skyloft is up: {report.url}")


@app.command("stop", rich_help_panel="Instance")
def stop_command(
    directory: Path | None = typer.Option(
        None, "--dir", help="Deployment root (default: found from the current directory)"
    ),
) -> None:
    """Stop the instance: the core and its modules. Nothing is deleted."""
    from skyloft.deploy import stop_instance

    try:
        stop_instance(_root(directory))
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo("Skyloft is stopped; the data is kept. Start it again: skyloft start")


@app.command("uninstall", rich_help_panel="Instance")
def uninstall_command(
    purge: bool = typer.Option(
        False, "--purge", help="Also delete the data, modules and settings; never the backups"
    ),
    yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation"),
    directory: Path | None = typer.Option(
        None, "--dir", help="Deployment root (default: found from the current directory)"
    ),
) -> None:
    """Remove the instance's containers. The data stays unless --purge."""
    from skyloft.deploy import load_config, uninstall_instance

    root = _root(directory)
    try:
        config = load_config(root)
        if purge and not yes:
            typer.echo(f"This deletes the data, modules, secrets and settings in {root}.")
            typer.echo(
                f"Backups stay in {config.backup_path(root)}. They hold no secret key unless"
            )
            typer.echo(
                "made with `skyloft backup now --include-key`: without it, secrets are lost."
            )
            if typer.prompt(f"Type the instance name ({config.name}) to delete") != config.name:
                typer.echo("nothing was deleted")
                raise typer.Exit(ExitCode.FAILED)
        report = uninstall_instance(root, purge=purge)
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"uninstalled {config.name}: {', '.join(report.removed) or 'nothing was installed'}")
    for path in report.left:
        typer.echo(f"  left: {path}")
    if not purge:
        typer.echo(f"  the data stays in {root}; `skyloft start` brings it back")
    typer.echo(f"  the image: docker image rm {config.image}")
    typer.echo("  this command: uv tool uninstall skyloft")


@app.command("restart", rich_help_panel="Instance")
def restart_command(
    directory: Path | None = typer.Option(
        None, "--dir", help="Deployment root (default: found from the current directory)"
    ),
    gate: float = typer.Option(120.0, "--gate", help="Seconds to wait for a healthy core"),
) -> None:
    """Stop, then start: the core and its modules."""
    from skyloft.deploy import restart_instance

    try:
        report = restart_instance(_root(directory), gate_seconds=gate)
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"Skyloft is up: {report.url}")


@app.command("logs", rich_help_panel="Instance")
def logs_command(
    tail: int = typer.Option(100, "--tail", min=1, help="Lines per container"),
    follow: bool = typer.Option(False, "--follow", "-f", help="Keep printing; Ctrl+C ends"),
    everything: bool = typer.Option(False, "--all", help="Caddy and the modules' containers too"),
    directory: Path | None = typer.Option(
        None, "--dir", help="Deployment root (default: found from the current directory)"
    ),
) -> None:
    """The last lines the core wrote."""
    from skyloft.deploy import show_logs

    try:
        code = show_logs(_root(directory), tail=tail, follow=follow, everything=everything)
    except SkyloftError as exc:
        raise _fail(exc) from None
    if code != 0:
        raise typer.Exit(ExitCode.FAILED)


@app.command("status", rich_help_panel="Instance")
def status_command(
    directory: Path | None = typer.Option(
        None, "--dir", help="Deployment root (default: found from the current directory)"
    ),
    as_json: bool = JsonOption,
) -> None:
    """Say whether the instance runs. Exit 0 when it does, 1 otherwise."""
    from dataclasses import asdict

    from skyloft.deploy import instance_status

    try:
        status = instance_status(_root(directory))
    except SkyloftError as exc:
        raise _fail(exc) from None
    if as_json:
        _echo_json(asdict(status))
    else:
        typer.echo(f"{status.name}: {status.state}")
        typer.echo(f"  address     {status.url}")
        core = f"version {status.core}" if status.core else "does not answer"
        typer.echo(f"  core        {core} (127.0.0.1:{status.port})")
        for n, item in enumerate(status.containers):
            health = f" ({item['health']})" if item["health"] else ""
            label = "containers" if n == 0 else ""
            typer.echo(f"  {label:<10}  {item['service']}: {item['state']}{health}")
        for n, change in enumerate(status.changes):
            typer.echo(f"  {'to apply' if n == 0 else '':<10}  {change}")
        if status.state in ("degraded", "unknown"):
            typer.echo("  hint: skyloft doctor")
        elif status.state != "running" or status.changes:
            typer.echo("  hint: skyloft start")
    if status.state != "running":
        raise typer.Exit(ExitCode.FAILED)


@app.command("update", rich_help_panel="Instance")
def update_command(
    version: str | None = typer.Argument(None, help="Release to run (default: the latest)"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask before updating"),
    from_request: bool = typer.Option(
        False, "--from-request", help="Take the version an admin requested in the shell"
    ),
    directory: Path | None = typer.Option(
        None, "--dir", help="Deployment root (default: found from the current directory)"
    ),
    gate: float = typer.Option(120.0, "--gate", help="Seconds to wait for a healthy core"),
) -> None:
    """Update Skyloft to the latest release; the data is saved first, a failure is undone."""
    import json

    from skyloft.deploy import REQUEST, run_update

    root = _root(directory)
    if from_request:
        path = root / REQUEST
        if not path.is_file():
            typer.echo("no update requested")
            return
        version = json.loads(path.read_text(encoding="utf-8"))["version"]
        path.unlink()  # consumed: the path unit must not fire again
    core_is_current = False
    if not version:
        version, core_is_current = _choose_latest(root, yes)
    if not core_is_current:
        try:
            status = run_update(root, version, gate_seconds=gate)
        except SkyloftError as exc:
            raise _fail(exc) from None
        for step in status["steps"]:
            typer.echo(step)
        if status["state"] != "done":
            raise typer.Exit(ExitCode.FAILED)
    _update_this_command(root, version)


def _choose_latest(root: Path, yes: bool) -> tuple[str, bool]:
    """The latest release, once accepted, and whether the core already runs it."""
    from packaging.version import InvalidVersion, Version

    from skyloft.deploy import LOCAL_IMAGE, instance_status, load_config
    from skyloft.release import latest_release

    try:
        latest = latest_release()
        image = load_config(root).image
        core = instance_status(root).core
    except SkyloftError as exc:
        raise _fail(exc) from None
    if core is None:  # stopped: its image tag tells, a local one was built with this command
        core = image.rsplit(":v", 1)[1] if ":v" in image else __version__
    try:
        core_is_current = Version(core) >= Version(latest.version)
    except InvalidVersion:
        raise _fail(Exception(
            f"update: this instance runs '{core}', which is not a release\n"
            f"  hint: skyloft update {latest.version}"
        )) from None  # fmt: skip
    if core_is_current and Version(__version__) >= Version(latest.version):
        typer.echo(f"Skyloft {core} is the latest version")
        raise typer.Exit(ExitCode.OK)
    typer.echo(f"Skyloft {latest.version} is available; this instance runs {core}\n")
    lines = latest.notes.splitlines()
    typer.echo("\n".join(lines[:30]) + ("\n…" if len(lines) > 30 else ""))
    typer.echo(f"\n{latest.page}")
    if Version(latest.version).major > Version(core).major:
        typer.echo("A major version: a module made for the previous one may need an update too.")
    if image == LOCAL_IMAGE and not core_is_current:
        typer.echo("The image built from your clone is replaced by the published one.")
    if not yes:
        try:
            accepted = typer.confirm("Update now?", default=True)
        except typer.Abort:  # no terminal to answer from, or Ctrl+C
            raise _fail(Exception("\nupdate: no answer\n  hint: skyloft update --yes")) from None
        if not accepted:
            typer.echo("nothing was changed")
            raise typer.Exit(ExitCode.FAILED)
    return latest.version, core_is_current


def _update_this_command(root: Path, version: str) -> None:
    """The command writes the deployment files: it follows the core, then applies its own."""
    import subprocess

    from skyloft.release import command_source, upgrade_command

    if version == __version__:
        return
    try:
        command = upgrade_command(version)
    except SkyloftError as exc:
        raise _fail(exc) from None
    if command is None:
        typer.echo(f"this command is still {__version__}: update it the way it was installed")
        typer.echo(f'  e.g. uv tool install --force "{command_source(version)}"')
        return
    typer.echo(f"this command: {version}")
    # The files of the running version have just been replaced: the new one does the rest.
    done = subprocess.run([str(command), "start", "--dir", str(root)])
    if done.returncode != 0:
        raise typer.Exit(ExitCode.FAILED)


secret_app = typer.Typer(
    no_args_is_help=True, help="Manage encrypted secrets (values never shown)."
)
app.add_typer(secret_app, name="secret", rich_help_panel="Data")


def _secret_store():
    from skyloft.config import Settings
    from skyloft.core.secrets import SecretStore

    settings = Settings()
    _migrate_or_exit(settings)
    try:
        return SecretStore.open(settings.state_root)
    except SkyloftError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(ExitCode.FAILED) from None


def _scope(module: str | None) -> str:
    from skyloft.core.secrets import INSTANCE, module_scope

    return module_scope(module) if module else INSTANCE


ModuleOption = typer.Option(None, "--module", "-m", help="Module scope (default: instance)")


@secret_app.command("set")
def secret_set(
    name: str,
    module: str | None = ModuleOption,
    expires: str | None = typer.Option(None, help="Expiry date, ISO 8601 (e.g. 2027-12-15)"),
    stdin: bool = typer.Option(False, "--stdin", help="Read the value from standard input"),
) -> None:
    """Store a secret. The value is prompted (hidden) or read from stdin, never an argument."""
    import sys
    from datetime import UTC, datetime

    expires_at = None
    if expires:
        try:
            expires_at = datetime.fromisoformat(expires)
        except ValueError:
            typer.echo(f"--expires: '{expires}' is not ISO 8601\n  hint: use YYYY-MM-DD", err=True)
            raise typer.Exit(ExitCode.USAGE) from None
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
    if stdin:
        value = sys.stdin.read().rstrip("\n")
    else:
        value = typer.prompt("value", hide_input=True, confirmation_prompt=True)
    if not value:
        typer.echo("value: empty\n  hint: a secret cannot be empty", err=True)
        raise typer.Exit(ExitCode.USAGE)
    _secret_store().set(_scope(module), name, value, expires_at=expires_at)
    typer.echo(f"secret '{name}' stored in scope '{_scope(module)}'")


@secret_app.command("list")
def secret_list(module: str | None = ModuleOption, as_json: bool = JsonOption) -> None:
    """List secret names and dates. Values are never shown."""
    import json
    from dataclasses import asdict

    infos = _secret_store().list(_scope(module) if module else None)
    if as_json:
        typer.echo(json.dumps([asdict(info) for info in infos], indent=2))
        return
    if not infos:
        typer.echo("no secrets")
        return
    for info in infos:
        mark = " (expired)" if info.expired() else ""
        typer.echo(f"{info.scope:<20} {info.name:<28} expires {info.expires_at or '-'}{mark}")


@secret_app.command("rotate-key")
def secret_rotate_key() -> None:
    """Re-encrypt every secret under a new master key (core stopped). Back up first."""
    from skyloft.config import Settings
    from skyloft.core.secrets import rotate_master_key

    settings = Settings()
    if _core_running(settings):
        raise _fail(
            Exception("the core is running: stop it first\n  hint: systemctl stop skyloft"),
            ExitCode.CORE_RUNNING,
        )
    try:
        count = rotate_master_key(settings.state_root)
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"{count} secret(s) re-encrypted; new key in {settings.state_root / 'secrets.key'}")
    typer.echo("  back it up apart from the instance: snapshots leave it out by default")


@secret_app.command("rm")
def secret_rm(name: str, module: str | None = ModuleOption) -> None:
    """Delete a secret."""
    if not _secret_store().delete(_scope(module), name):
        typer.echo(f"secret '{name}' is not set in scope '{_scope(module)}'", err=True)
        raise typer.Exit(ExitCode.FAILED)
    typer.echo(f"secret '{name}' deleted")


@app.command(rich_help_panel="Data")
def gc(
    dry_run: bool = typer.Option(False, "--dry-run", help="Report without deleting"),
    jobs_days: int = typer.Option(30, help="Delete finished jobs older than this many days"),
    grace_hours: float = typer.Option(1.0, help="Keep orphaned blobs at least this long"),
    cache: bool = typer.Option(False, "--cache", help="Also empty what modules can rebuild"),
) -> None:
    """Collect orphaned blobs (through their module) and expired jobs."""
    from datetime import timedelta

    from skyloft.app import create_app
    from skyloft.config import Settings

    settings = Settings()
    _migrate_or_exit(settings)
    runtime = create_app(settings).state.skyloft  # loads modules: their deleters register
    report = runtime.storage.gc(
        grace=timedelta(hours=grace_hours), job_retention=timedelta(days=jobs_days), dry_run=dry_run
    )
    verb = "would delete" if dry_run else "deleted"
    typer.echo(f"{verb} {report.blobs_deleted} blob(s), {report.bytes_released} bytes")
    typer.echo(f"{verb} {report.jobs_deleted} finished job(s) older than {jobs_days} days")
    for kept in report.blobs_kept:
        typer.echo(f"kept {kept}")
    if cache:
        from skyloft.core.cache import clear

        for module_id, size in clear(settings.cache_root, dry_run=dry_run).items():
            typer.echo(f"{verb} the cache of {module_id}: {size} bytes")


@app.command(rich_help_panel="Advanced")
def serve(
    host: str | None = typer.Option(None, help="Bind address (default: from settings)"),
    port: int | None = typer.Option(None, help="Bind port (default: from settings)"),
    reload: bool = typer.Option(
        False, "--reload", help="Auto-reload on code changes (dev mode only)"
    ),
) -> None:
    """Run the core alone in this terminal, without Docker (development, own service)."""
    import uvicorn

    from skyloft.config import Settings
    from skyloft.core.private import is_private

    settings = Settings()
    if reload and not settings.dev:
        raise _fail(
            Exception(
                "--reload: only in dev mode (it re-imports code on every save)\n"
                "  hint: SKYLOFT_DEV=1 skyloft serve --reload, never on a real instance"
            ),
            ExitCode.USAGE,
        )
    if is_private(host or settings.host) is False and (host or settings.host) not in ANY:
        raise _fail(
            Exception(
                f"--host: {host or settings.host} is a public address\n"
                "  hint: Skyloft is never public; bind a LAN, VPN or loopback address"
            ),
            ExitCode.USAGE,
        )
    _migrate_or_exit(settings)
    uvicorn.run(
        "skyloft.app:create_app",
        factory=True,
        host=host or settings.host,
        port=port or settings.port,
        reload=reload,
        log_level=settings.log_level,
        proxy_headers=False,  # the core's own middleware reads them, from trusted proxies
        # An open page keeps a live connection for ever: a stop or a restart does not wait it out.
        timeout_graceful_shutdown=GRACEFUL_STOP_S,
    )


@app.command("lock", rich_help_panel="Advanced")
def lock_command(
    check: bool = typer.Option(
        False, "--check", help="Only compare skyloft.lock with modules/; exit 1 on drift"
    ),
    as_json: bool = typer.Option(False, "--json", help="With --check: machine-readable"),
) -> None:
    """Record what modules/ holds in skyloft.lock, or check that they still agree."""
    from skyloft.config import Settings
    from skyloft.core.lockfile import LockError, Lockfile, drift, lock_current

    settings = Settings()
    if check:
        try:
            lock = Lockfile.load(settings.lock_path)
        except LockError as exc:
            raise _fail(exc) from None
        found = drift(lock, settings.modules_root)
        if as_json:
            _echo_json(
                {
                    "modules": len(lock.modules),
                    "drift": [
                        {"module": d.module, "kind": d.kind, "message": d.message} for d in found
                    ],
                }
            )
            raise typer.Exit(ExitCode.FAILED if found else ExitCode.OK)
        for item in found:
            typer.echo(f"drift: {item}", err=True)
        if found:
            typer.echo(
                "  hint: reinstall the module, or `skyloft lock` to accept the change", err=True
            )
            raise typer.Exit(ExitCode.FAILED)
        typer.echo(f"{settings.lock_path.name}: {len(lock.modules)} module(s), no drift")
        return
    lock, skipped = lock_current(settings.modules_root)
    for item in skipped:
        typer.echo(f"skipped {item}", err=True)
    lock.save(settings.lock_path)
    typer.echo(f"{settings.lock_path}: {len(lock.modules)} module(s) locked")


module_app = typer.Typer(no_args_is_help=True, help="Install, inspect, build and check modules.")
app.add_typer(module_app, name="module", rich_help_panel="Modules")
trust_app = typer.Typer(no_args_is_help=True, help="Keys this instance trusts.")
app.add_typer(trust_app, name="trust", rich_help_panel="Modules")


@module_app.command("list", rich_help_panel="Use modules")
def module_list(as_json: bool = JsonOption) -> None:
    """List discovered modules and their state."""
    import json

    from skyloft.app import create_app
    from skyloft.config import Settings

    settings = Settings()
    _migrate_or_exit(settings)
    runtime = create_app(settings).state.skyloft
    modules = runtime.registry.all()

    if as_json:
        typer.echo(json.dumps([module.to_dict() for module in modules], indent=2))
        return

    if not modules:
        typer.echo(f"no modules found in {runtime.settings.modules_root}")
        return

    for module in modules:
        version = module.version or "-"
        typer.echo(
            f"{module.state.value:<12} {module.module_id:<16} {version:<8} {module.error or ''}"
        )
        for warning in module.warnings:
            typer.echo(f"{'':<12} {'':<16} {'':<8} warning: {warning}")


@module_app.command("new", rich_help_panel="Write a module")
def module_new(
    module_id: str = typer.Argument(..., help="Module id, kebab-case"),
    template: str = typer.Option("minimal", "--template", help="minimal or tab-job"),
    name: str | None = typer.Option(None, "--name", help="Display name (default: from the id)"),
    directory: Path | None = typer.Option(None, "--dir", help="Target (default: ./<id>)"),
) -> None:
    """Scaffold a module repository: manifest, backend, UI, tests, CI, README."""
    from skyloft.scaffold import new_module

    try:
        made = new_module(module_id, directory or Path(module_id), template=template, name=name)
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"created {made.root} ({len(made.files)} files, template {template})")
    typer.echo(f"  next: cd {made.root} && uv sync && uv run pytest")


@module_app.command("lint", rich_help_panel="Write a module")
def module_lint(
    directory: Path = typer.Argument(Path("."), help="Module source directory"),
    strict: bool = typer.Option(False, "--strict", help="Fail on warnings too"),
    as_json: bool = JsonOption,
) -> None:
    """Check a module before it ships: manifest, SDK, contracts, UI, imports, size."""
    from dataclasses import asdict

    from skyloft.lint import lint_module

    report = lint_module(directory)
    failed = report.errors or (strict and report.warnings)
    if as_json:
        _echo_json({"findings": [asdict(f) for f in report.findings], "ok": not failed})
        raise typer.Exit(ExitCode.FAILED if failed else ExitCode.OK)
    if report.findings:
        typer.echo(report.render(), err=True)
    summary = f"{len(report.errors)} error(s), {len(report.warnings)} warning(s)"
    if failed:
        typer.echo(summary, err=True)
        raise typer.Exit(ExitCode.FAILED)
    typer.echo(f"{directory}: ok ({summary})")


def _module_info(settings, module_id: str) -> dict[str, object]:
    from skyloft.app import create_app
    from skyloft.core.db import module_state_dir
    from skyloft.core.lockfile import LockError, Lockfile

    runtime = create_app(settings).state.skyloft
    module = runtime.registry.get(module_id)
    if module is None:
        raise _fail(
            Exception(
                f"module '{module_id}' is not installed\n  hint: skyloft module list lists them"
            ),
            ExitCode.USAGE,
        )
    info = module.to_dict()
    manifest = module.manifest
    if manifest is not None:
        info |= {
            "name": manifest.module.name,
            "description": manifest.module.description,
            "api": str(manifest.module.api),
            "sdk": manifest.module.sdk,
            "permissions": manifest.permissions.model_dump(),
            "access": {name: str(role) for name, role in manifest.access.items()},
            "jobs": [job.id for job in manifest.jobs],
            "schedules": [schedule.id for schedule in manifest.schedules],
            "services": [service.id for service in manifest.services],
            "public_paths": list(manifest.public.paths),
        }
    try:
        entry = Lockfile.load(settings.lock_path).modules.get(module_id)
    except LockError:
        entry = None
    info["lock"] = entry.to_dict() if entry else None
    state = module_state_dir(settings.state_root, module_id)
    info["state_bytes"] = (
        sum(p.stat().st_size for p in state.rglob("*") if p.is_file()) if state.is_dir() else 0
    )
    return info


@module_app.command("info", rich_help_panel="Use modules")
def module_info(
    module_id: str = typer.Argument(..., help="Installed module id"),
    as_json: bool = JsonOption,
) -> None:
    """Everything about one installed module: state, manifest, lock entry, state size."""
    from skyloft.config import Settings

    settings = Settings()
    _migrate_or_exit(settings)
    info = _module_info(settings, module_id)
    if as_json:
        _echo_json(info)
        return
    typer.echo(f"{info['id']} {info['version'] or '-'}  {info['state']} ({info['health']})")
    for key in ("name", "description", "error"):
        if info.get(key):
            typer.echo(f"  {key}: {info[key]}")
    if info.get("last_error"):
        last = info["last_error"]
        typer.echo(f"  last error: {last['where']} at {last['at']}: {last['message']}")
    for key in ("provides", "requires", "jobs", "schedules", "services", "public_paths"):
        if info.get(key):
            typer.echo(f"  {key}: {', '.join(info[key])}")
    if info.get("access"):
        typer.echo("  access: " + ", ".join(f"{k}={v}" for k, v in info["access"].items()))
    lock = info["lock"]
    typer.echo(f"  lock: {lock['source']} {lock['version']}" if lock else "  lock: not locked")
    typer.echo(f"  state: {info['state_bytes']} bytes")


@module_app.command("audit", rich_help_panel="Use modules")
def module_audit(
    module_id: str = typer.Argument(..., help="Module id (installed or not)"),
    since: str | None = typer.Option(None, "--since", help="ISO date or datetime"),
    action: str | None = typer.Option(None, "--action", help="Action prefix, e.g. secret."),
    limit: int = typer.Option(50, "--limit", min=1, max=1000),
    as_json: bool = JsonOption,
) -> None:
    """The audit log of one module, newest first (who did what, outcome)."""
    from skyloft.config import Settings
    from skyloft.core.audit import AuditLog
    from skyloft.core.db import core_db_path

    settings = Settings()
    _migrate_or_exit(settings)
    rows = AuditLog(core_db_path(settings.state_root)).query(
        module=module_id, action=action, since=since, limit=limit
    )
    if as_json:
        _echo_json(rows)
        return
    if not rows:
        typer.echo(f"no audit entries for '{module_id}'")
        return
    for row in rows:
        typer.echo(
            f"{row['at']}  {row.get('principal') or '-':<16} {row['action']:<28} "
            f"{row.get('outcome') or ''} {row.get('target') or ''}".rstrip()
        )


def _container(module_id: str, action: str, *extra: str, directory: Path | None) -> str:
    from skyloft.deploy import module_compose

    root = _root(directory)
    try:
        done = module_compose(root, module_id, action, *extra)
    except SkyloftError as exc:
        raise _fail(exc, ExitCode.USAGE) from None
    if done.returncode != 0:
        raise _fail(Exception(f"docker compose {action}: {(done.stderr or done.stdout).strip()}"))
    return done.stdout


DirOption = typer.Option(None, "--dir", help="Deployment root (default: SKYLOFT_HOME)")


@module_app.command("logs", rich_help_panel="Use modules")
def module_logs(
    module_id: str = typer.Argument(..., help="Container module id"),
    tail: int = typer.Option(100, "--tail", min=1, help="Lines per container"),
    directory: Path | None = DirOption,
) -> None:
    """The last lines a container module wrote."""
    typer.echo(_container(module_id, "logs", "--no-color", "--tail", str(tail),
                          directory=directory), nl=False)  # fmt: skip


@module_app.command("start", rich_help_panel="Use modules")
def module_start(
    module_id: str = typer.Argument(..., help="Container module id"),
    directory: Path | None = DirOption,
) -> None:
    """Start a container module; the core keeps running."""
    _container(module_id, "start", directory=directory)
    typer.echo(f"started {module_id}")


@module_app.command("stop", rich_help_panel="Use modules")
def module_stop(
    module_id: str = typer.Argument(..., help="Container module id"),
    directory: Path | None = DirOption,
) -> None:
    """Stop a container module; its API answers 502 until it starts again."""
    _container(module_id, "stop", directory=directory)
    typer.echo(f"stopped {module_id}")


@module_app.command("keygen", rich_help_panel="Write a module")
def module_keygen(
    out: Path = typer.Option(..., "--out", help="Where to write the private key (keep it secret)"),
) -> None:
    """Create an Ed25519 signing key; prints the public key to publish."""
    import os

    from skyloft.core.artifacts import generate_key

    if out.exists():
        raise _fail(
            Exception(f"{out}: exists\n  hint: pick another path; keys are never overwritten")
        )
    private, public = generate_key()
    try:
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Private from its first byte, and never over a file that just appeared.
        handle = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except OSError as exc:
        raise _fail(Exception(f"{out}: cannot write it: {exc.strerror}")) from None
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(private + "\n")
    typer.echo(f"private key: {out}")
    typer.echo(f"public key:  {public}")


@module_app.command("pack", rich_help_panel="Write a module")
def module_pack(
    directory: Path = typer.Argument(..., help="Module source directory"),
    key: Path | None = typer.Option(None, "--key", help="Private key to sign with"),
    out: Path = typer.Option(Path("dist"), "--out", help="Output directory"),
) -> None:
    """Build <id>-<version>.tar.gz with checksums (and a signature with --key)."""
    from skyloft.core.artifacts import load_private, pack, sha256_file

    try:
        target = pack(directory, out, load_private(key) if key else None)
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"{target}  sha256 {sha256_file(target)}{'' if key else '  (unsigned)'}")


@module_app.command("verify", rich_help_panel="Write a module")
def module_verify(
    artifact: Path = typer.Argument(..., help="Artifact file"),
    sha256: str | None = typer.Option(None, "--sha256", help="Expected sha256 (from a registry)"),
    trust: str = typer.Option("official", "--trust", help="Accept: official or community"),
    as_json: bool = JsonOption,
) -> None:
    """Check an artifact (hashes, signature, manifest) without installing anything."""
    from skyloft.config import Settings
    from skyloft.core.artifacts import Keyring, verify_artifact

    allow = frozenset({"official"} if trust == "official" else {"official", "community"})
    try:
        verified = verify_artifact(
            artifact, Keyring.load(Settings().trust_path), expected_sha256=sha256, allow=allow
        )
    except SkyloftError as exc:
        raise _fail(exc) from None
    if as_json:
        _echo_json(
            {
                "module": verified.manifest.id,
                "version": verified.manifest.version,
                "trust": verified.trust,
                "signer": verified.signer,
                "files": len(verified.files),
            }
        )
        return
    signer = f"signed by {verified.signer}" if verified.signer else "unsigned"
    typer.echo(
        f"{verified.manifest.id} {verified.manifest.version}: {verified.trust}, {signer}, "
        f"{len(verified.files)} file(s) verified"
    )


def _installer(settings):
    from skyloft.core.artifacts import Keyring, RegistryClient
    from skyloft.core.install import Installer

    return Installer(
        modules_root=settings.modules_root,
        state_root=settings.state_root,
        lock_path=settings.lock_path,
        keyring=Keyring.load(settings.trust_path),
        registry=RegistryClient(settings.registry_url, settings.cache_root / "registry"),
    )


def _restart_hint(settings, what: str) -> None:
    from skyloft.deploy import COMPOSE

    how = "skyloft start" if (settings.home / COMPOSE).is_file() else "systemctl restart skyloft"
    typer.echo(f"  restart the core to {what} ({how})")


def _allow(trust: str) -> frozenset[str]:
    if trust not in ("official", "community"):
        raise _fail(
            Exception(f"--trust: '{trust}' is not a level\n  hint: official or community"),
            ExitCode.USAGE,
        )
    return frozenset({"official"} if trust == "official" else {"official", "community"})


@module_app.command("install", rich_help_panel="Use modules")
def module_install(
    sources: list[str] = typer.Argument(
        ..., metavar="MODULE...", help="Registry ids, or .tar.gz artifact files"
    ),
    version: str | None = typer.Option(
        None, "--version", help="Exact version (one module of the registry)"
    ),
    trust: str = typer.Option("official", "--trust", help="Accept: official or community"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Verify and print the plan only"),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Also install the required modules without asking"
    ),
) -> None:
    """Install modules with everything they require: all of it, or nothing."""
    from skyloft.config import Settings

    if version is not None and len(set(sources)) > 1:
        raise _fail(
            Exception("--version: only for one module\n  hint: install that one on its own"),
            ExitCode.USAGE,
        )
    settings = Settings()
    _migrate_or_exit(settings)
    installer, allow = _installer(settings), _allow(trust)
    try:
        order = installer.order(sources, version=version, allow=allow)
    except SkyloftError as exc:
        raise _fail(exc) from None
    offers, plan = order.offers, order.plan
    for module_id in order.there:
        typer.echo(f"{module_id} {offers[module_id].installed} is already installed")
    if not order.wanted:
        return
    if plan.problems:
        raise _fail(Exception("install: " + "\n".join(plan.problems)))
    names = " ".join(dict.fromkeys(sources))
    how = "" if trust == "official" else f" --trust {trust}"  # the hint works as it is
    for contract, options in plan.choices.items():
        raise _fail(
            Exception(
                f"install: {contract} is required, and several modules provide it: "
                f"{', '.join(options)}\n  hint: add the one you want: "
                f"skyloft module install {names} {options[0]}{how}"
            )
        )
    required = [m for m in plan.install if m not in order.wanted]
    for module_id in required:
        by = ", ".join(plan.needed_by[module_id])
        typer.echo(f"also {module_id} {offers[module_id].version}, required by {by}")
    if dry_run:
        try:
            installer.verify_all(order, allow=allow)
        except SkyloftError as exc:
            raise _fail(exc) from None
        for module_id in plan.install:
            offer = offers[module_id]
            typer.echo(f"would install {module_id} {offer.version} ({offer.trust or 'community'})")
        return
    if required and not yes:
        if not sys.stdin.isatty():
            raise _fail(
                Exception(
                    "install: other modules are required (listed above)\n"
                    f"  hint: skyloft module install {names} --yes{how}"
                )
            )
        if not typer.confirm(f"Install {len(plan.install)} modules?", default=True):
            typer.echo("nothing was installed")
            raise typer.Exit(ExitCode.FAILED)
    try:
        reports = installer.install_all(order, allow=allow)
    except SkyloftError as exc:
        raise _fail(exc) from None
    for report in reports:
        typer.echo(f"installed {report.module} {report.version} ({report.trust}, {report.source})")
    _restart_hint(settings, "mount " + ("it" if len(reports) == 1 else "them"))


@module_app.command("update", rich_help_panel="Use modules")
def module_update(
    module_id: str = typer.Argument(..., help="Installed module id"),
    source: str | None = typer.Option(None, "--from", help="Artifact file instead of the registry"),
    version: str | None = typer.Option(None, "--version", help="Exact version (registry only)"),
    trust: str = typer.Option("official", "--trust", help="Accept: official or community"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Verify and print the plan only"),
) -> None:
    """Install a newer release; the replaced one is kept for `module rollback`."""
    from skyloft.config import Settings

    settings = Settings()
    _migrate_or_exit(settings)
    try:
        report = _installer(settings).update(
            module_id, source=source, version=version, allow=_allow(trust), dry_run=dry_run
        )
    except SkyloftError as exc:
        raise _fail(exc) from None
    if report.dry_run:
        typer.echo(f"would update {module_id} to {report.version}: " + " → ".join(report.steps))
        return
    typer.echo(
        f"updated {module_id} to {report.version}; `skyloft module rollback {module_id}` undoes it"
    )
    _restart_hint(settings, "load it")


@module_app.command("rollback", rich_help_panel="Use modules")
def module_rollback(module_id: str = typer.Argument(..., help="Installed module id")) -> None:
    """Restore the code, state and lock entry the last update replaced."""
    from skyloft.config import Settings

    settings = Settings()
    try:
        report = _installer(settings).rollback(module_id)
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"rolled back {module_id} to {report.version}")
    _restart_hint(settings, "load it")


@module_app.command("uninstall", rich_help_panel="Use modules")
def module_uninstall(
    modules: list[str] = typer.Argument(..., metavar="MODULE...", help="Installed module ids"),
    purge: bool = typer.Option(
        False, "--purge", help="Also delete their state, settings and scoped secrets"
    ),
) -> None:
    """Remove modules' code, in any order. State and secrets are kept unless --purge."""
    from skyloft.config import Settings
    from skyloft.core.install import uninstall_all

    settings = Settings()
    _migrate_or_exit(settings)
    try:
        reports = uninstall_all(
            modules,
            modules_root=settings.modules_root,
            state_root=settings.state_root,
            lock_path=settings.lock_path,
            cache_root=settings.cache_root,
            purge=purge,
        )
    except SkyloftError as exc:
        raise _fail(exc) from None
    for report in reports:
        typer.echo(f"uninstalled {report.module}")
        if report.purged:
            typer.echo(f"  purged its state, settings and {report.secrets_removed} secret(s)")
        elif report.kept_path is not None:
            typer.echo(f"  kept {report.kept_path} ({report.kept_bytes} bytes); --purge removes it")
    _restart_hint(settings, "unmount " + ("it" if len(reports) == 1 else "them"))


registry_app = typer.Typer(no_args_is_help=True, help="Build a static module registry.")
app.add_typer(registry_app, name="registry", rich_help_panel="Advanced")


@registry_app.command("publish")
def registry_publish(
    artifact: Path = typer.Argument(..., help="Signed artifact (.tar.gz)"),
    directory: Path = typer.Option(Path("registry"), "--dir", help="Registry directory"),
    allow_unsigned: bool = typer.Option(
        False, "--allow-unsigned", help="Accept an unsigned artifact (test registries only)"
    ),
) -> None:
    """Verify an artifact and add it to registry.json; serve the directory as-is."""
    from skyloft.config import Settings
    from skyloft.core.artifacts import Keyring, publish

    try:
        release = publish(
            artifact,
            directory,
            Keyring.load(Settings().trust_path),
            allow_unsigned=allow_unsigned,
        )
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"published {release.module} {release.version} → {directory / release.url}")


@trust_app.command("add")
def trust_add(
    name: str = typer.Argument(..., help="Who the key belongs to"),
    public: str = typer.Argument(..., help="Base64 Ed25519 public key"),
) -> None:
    """Trust a community author's key (never official: that list ships with the core)."""
    from skyloft.config import Settings
    from skyloft.core.artifacts import add_trusted_key

    try:
        kid = add_trusted_key(Settings().trust_path, name, public)
    except SkyloftError as exc:
        raise _fail(exc) from None
    typer.echo(f"trusted '{name}' ({kid}) as community")


@trust_app.command("list")
def trust_list(as_json: bool = JsonOption) -> None:
    """Keys that can sign installable modules, with their level."""
    from skyloft.config import Settings
    from skyloft.core.artifacts import Keyring

    ring = Keyring.load(Settings().trust_path)
    if as_json:
        _echo_json(
            [
                {"id": kid, "level": level, "name": name}
                for kid, (_, level, name) in sorted(ring.keys.items())
            ]
        )
        return
    if not ring.keys:
        typer.echo("no trusted keys (official list empty, trust.toml absent)")
    for kid, (_, level, name) in sorted(ring.keys.items(), key=lambda item: item[1][1:]):
        typer.echo(f"{kid}  {level:<10} {name}")


backup_app = typer.Typer(
    no_args_is_help=True,
    help="Snapshots of the instance state: take, list, verify. Restore with `skyloft restore`.",
)
app.add_typer(backup_app, name="backup", rich_help_panel="Data")


def _fail(exc: Exception, code: ExitCode = ExitCode.FAILED) -> typer.Exit:
    typer.echo(str(exc), err=True)
    return typer.Exit(code)


def _core_running(settings) -> bool:
    import socket

    try:
        with socket.create_connection((settings.host, settings.port), timeout=0.5):
            return True
    except OSError:
        return False


def _snapshot_path(settings, name: str | None) -> Path:
    from skyloft.core.backup import BackupError, list_snapshots

    if name is None:
        snapshots = list_snapshots(settings.backup_root)
        if not snapshots:
            raise _fail(
                BackupError(
                    str(settings.backup_root), "no snapshot yet", "run `skyloft backup now` first"
                )
            )
        return snapshots[-1]
    candidate = Path(name)
    if not candidate.exists():
        for option in (
            settings.backup_root / name,
            settings.backup_root / f"skyloft-{name}.tar.gz",
        ):
            if option.exists():
                return option
        raise _fail(
            BackupError(name, "no such snapshot", "list them with `skyloft backup list`"),
            ExitCode.USAGE,
        )
    return candidate


@backup_app.command("now")
def backup_now(
    include_key: bool = typer.Option(
        False, "--include-key", help="Also archive the master key (only to an encrypted target)"
    ),
    keep: int | None = typer.Option(None, "--keep", help="Then keep only the N newest snapshots"),
) -> None:
    """Take a consistent snapshot of state/ (safe while the core runs)."""
    from skyloft.config import Settings
    from skyloft.core.backup import BackupError, prune, snapshot

    settings = Settings()
    try:
        snap = snapshot(settings.state_root, settings.backup_root, include_key=include_key)
        pruned = prune(settings.backup_root, keep) if keep is not None else []
    except BackupError as exc:
        raise _fail(exc) from None
    typer.echo(f"snapshot {snap.id}: {snap.files} file(s) → {snap.path}")
    if not snap.key_included:
        typer.echo("  note: the master key is not in the archive; keep state/secrets.key apart")
    for path in pruned:
        typer.echo(f"pruned {path.name}")


@backup_app.command("list")
def backup_list(as_json: bool = JsonOption) -> None:
    """List snapshots, oldest first."""
    import json

    from skyloft.config import Settings
    from skyloft.core.backup import BackupError, list_snapshots, read_manifest

    settings = Settings()
    rows = []
    for path in list_snapshots(settings.backup_root):
        try:
            manifest = read_manifest(path)
            rows.append(
                {
                    "id": manifest["id"],
                    "created_at": manifest["created_at"],
                    "core_version": manifest["core_version"],
                    "files": len(manifest["files"]),
                    "key_included": manifest["key_included"],
                    "reason": manifest.get("reason"),
                    "bytes": path.stat().st_size,
                    "path": str(path),
                }
            )
        except BackupError as exc:
            rows.append({"id": path.name, "error": str(exc), "path": str(path)})
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        typer.echo(f"no snapshots in {settings.backup_root}")
        return
    for row in rows:
        if "error" in row:
            typer.echo(f"{row['id']:<28} unreadable")
            continue
        key = " +key" if row["key_included"] else ""
        typer.echo(
            f"{row['id']:<28} {row['created_at']:<26} {row['files']:>5} files "
            f"{row['bytes']:>12} B  core {row['core_version']}{key}"
            + (f"  ({row['reason']})" if row["reason"] else "")
        )


@backup_app.command("verify")
def backup_verify(
    snapshot_name: str | None = typer.Argument(None, metavar="[SNAPSHOT]", help="Default: latest"),
) -> None:
    """Restore a snapshot into a scratch directory and compare every hash."""
    from skyloft.config import Settings
    from skyloft.core.backup import BackupError, restore_test

    settings = Settings()
    archive = _snapshot_path(settings, snapshot_name)
    try:
        manifest = restore_test(archive, settings.state_root, modules_root=settings.modules_root)
    except BackupError as exc:
        raise _fail(exc) from None
    typer.echo(f"snapshot {manifest['id']}: {len(manifest['files'])} file(s) restored and match")


@app.command(rich_help_panel="Data")
def restore(
    snapshot_name: str = typer.Argument(..., metavar="SNAPSHOT", help="Id, file name or path"),
    yes: bool = typer.Option(False, "--yes", help="Do not ask for confirmation"),
) -> None:
    """Replace state/ with a snapshot. The core must be stopped; the old state is kept."""
    from skyloft.config import Settings
    from skyloft.core.backup import BackupError
    from skyloft.core.backup import restore as restore_state
    from skyloft.deploy import COMPOSE

    settings = Settings()
    archive = _snapshot_path(settings, snapshot_name)
    deployed = (settings.home / COMPOSE).is_file()
    # Container modules hold the state open too: stop the whole deployment.
    stop = "skyloft stop" if deployed else "systemctl stop skyloft"
    if _core_running(settings):
        raise _fail(
            BackupError(
                f"{settings.host}:{settings.port}",
                "the core is running; restoring would swap open databases",
                f"stop it ({stop}) and run the restore again",
            ),
            ExitCode.CORE_RUNNING,
        )
    if not yes and not typer.confirm(f"Replace {settings.state_root} with {archive.name}?"):
        raise typer.Exit(ExitCode.FAILED)
    try:
        previous = restore_state(archive, settings.state_root, modules_root=settings.modules_root)
    except BackupError as exc:
        raise _fail(exc) from None
    typer.echo(f"restored {archive.name} into {settings.state_root}")
    if previous is not None:
        typer.echo(f"  previous state kept in {previous}")
    start = "skyloft start" if deployed else "systemctl start skyloft"
    typer.echo(f"  start it again: {start}")


@app.command(rich_help_panel="Instance")
def version(as_json: bool = JsonOption) -> None:
    """Print the core version."""
    from skyloft import MODULE_API, SDK_VERSION

    if as_json:
        _echo_json({"version": __version__, "sdk": SDK_VERSION, "module_api": MODULE_API})
        return
    typer.echo(__version__)


def main() -> None:
    app()


if __name__ == "__main__":
    main()

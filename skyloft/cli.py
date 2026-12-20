"""Command line entry point.

M1 ships the minimum needed to run and inspect an instance. Install/uninstall/update
arrive with M3; the command names are already reserved here.
"""

from __future__ import annotations

import typer

from skyloft import __version__
from skyloft.core.errors import SkyloftError

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Skyloft core: serve an instance and inspect its modules.",
)


def _migrate_or_exit(settings) -> None:
    """Run core migrations up front so a failure prints a diagnostic, not a traceback."""
    from skyloft.core.db import migrate_core

    try:
        migrate_core(settings.state_root)
    except SkyloftError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None


@app.command()
def serve(
    host: str | None = typer.Option(None, help="Bind address (default: from settings)"),
    port: int | None = typer.Option(None, help="Bind port (default: from settings)"),
    reload: bool = typer.Option(False, "--reload", help="Auto-reload on code changes (dev)"),
) -> None:
    """Start the core."""
    import uvicorn

    from skyloft.config import Settings

    settings = Settings()
    _migrate_or_exit(settings)
    uvicorn.run(
        "skyloft.app:create_app",
        factory=True,
        host=host or settings.host,
        port=port or settings.port,
        reload=reload,
        log_level=settings.log_level,
        proxy_headers=False,  # the core's own middleware reads them, from trusted proxies
    )


@app.command("doctor")
def doctor(
    url: str | None = typer.Option(
        None, "--url", help="Address the browser uses (default: http://host:port)"
    ),
) -> None:
    """Check the instance as a browser sees it. Exit 0 clean, 1 warnings, 2 errors."""
    from skyloft.config import Settings
    from skyloft.core.doctor import run

    if url is None:
        settings = Settings()
        url = f"http://{settings.host}:{settings.port}"
    checks, code = run(url)
    for check in checks:
        typer.echo(check.render())
    raise typer.Exit(code)


@app.command("modules")
def modules_command(
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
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


secret_app = typer.Typer(
    no_args_is_help=True, help="Manage encrypted secrets (values never shown)."
)
app.add_typer(secret_app, name="secret")


def _secret_store():
    from skyloft.config import Settings
    from skyloft.core.secrets import SecretStore

    settings = Settings()
    _migrate_or_exit(settings)
    try:
        return SecretStore.open(settings.state_root)
    except SkyloftError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None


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
            raise typer.Exit(2) from None
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
    if stdin:
        value = sys.stdin.read().rstrip("\n")
    else:
        value = typer.prompt("value", hide_input=True, confirmation_prompt=True)
    if not value:
        typer.echo("value: empty\n  hint: a secret cannot be empty", err=True)
        raise typer.Exit(2)
    _secret_store().set(_scope(module), name, value, expires_at=expires_at)
    typer.echo(f"secret '{name}' stored in scope '{_scope(module)}'")


@secret_app.command("list")
def secret_list(
    module: str | None = ModuleOption,
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output"),
) -> None:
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


@secret_app.command("rm")
def secret_rm(name: str, module: str | None = ModuleOption) -> None:
    """Delete a secret."""
    if not _secret_store().delete(_scope(module), name):
        typer.echo(f"secret '{name}' is not set in scope '{_scope(module)}'", err=True)
        raise typer.Exit(1)
    typer.echo(f"secret '{name}' deleted")


@app.command()
def gc(
    dry_run: bool = typer.Option(False, "--dry-run", help="Report without deleting"),
    jobs_days: int = typer.Option(30, help="Delete finished jobs older than this many days"),
    grace_hours: float = typer.Option(1.0, help="Keep orphaned blobs at least this long"),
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


@app.command()
def version() -> None:
    """Print the core version."""
    typer.echo(__version__)


def main() -> None:
    app()


if __name__ == "__main__":
    main()

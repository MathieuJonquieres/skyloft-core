"""Command line entry point.

M1 ships the minimum needed to run and inspect an instance. Install/uninstall/update
arrive with M3; the command names are already reserved here.
"""

from __future__ import annotations

import typer

from skyloft import __version__

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Skyloft core: serve an instance and inspect its modules.",
)


def _migrate_or_exit(settings) -> None:
    """Run core migrations up front so a failure prints a diagnostic, not a traceback."""
    from skyloft.core.db import migrate_core
    from skyloft.core.errors import SkyloftError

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
    )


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


@app.command()
def version() -> None:
    """Print the core version."""
    typer.echo(__version__)


def main() -> None:
    app()


if __name__ == "__main__":
    main()

"""Run a throwaway Skyloft instance, loopback only, state inside the repository.

The guard is the point: no flag exposes the port, no path outside the checkout is accepted,
and nothing touches Docker, systemd or the tailnet. See docs/planning/environments.md.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_HOME = ".dev"


def resolve_home(raw: str) -> Path:
    """Accept only a directory strictly inside the repository."""
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = REPO / candidate
    candidate = candidate.resolve()
    if candidate == REPO or not candidate.is_relative_to(REPO):
        raise SystemExit(
            f"refusing SKYLOFT_HOME={candidate}\n"
            f"  hint: use a directory inside {REPO}, for example .dev"
        )
    return candidate


def ensure_port_free(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((HOST, port))
        except OSError as exc:
            raise SystemExit(
                f"port {port} is already in use on {HOST}: {exc}\n"
                f"  hint: choose another port with --port"
            ) from exc


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--home", default=DEFAULT_HOME, help="state directory inside the repo")
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args(argv)

    home = resolve_home(args.home)
    ensure_port_free(args.port)
    (home / "state").mkdir(parents=True, exist_ok=True)

    os.environ["SKYLOFT_HOME"] = str(home)
    os.environ["SKYLOFT_MODULES_DIR"] = str(REPO / "modules")
    os.environ["SKYLOFT_STATE_DIR"] = str(home / "state")
    os.environ["SKYLOFT_LOG_LEVEL"] = args.log_level

    print(
        f"Skyloft dev sandbox\n"
        f"  url    http://{HOST}:{args.port}\n"
        f"  state  {home / 'state'}\n"
        f"  loopback only · no Docker · no tailnet · reset with 'rm -rf {home.name}'\n"
    )

    import uvicorn

    from skyloft.app import create_app

    uvicorn.run(create_app(), host=HOST, port=args.port, log_level=args.log_level)
    return 0


if __name__ == "__main__":
    sys.exit(main())

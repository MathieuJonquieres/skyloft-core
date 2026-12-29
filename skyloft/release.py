"""What `skyloft update` needs beyond the instance: the latest release, and this command.

GitHub is asked only when the operator types the command; the request says nothing about
the instance.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from skyloft.deploy import VERSION, DeployError

REPOSITORY = "https://github.com/MathieuJonquieres/skyloft-core"
LATEST = "https://api.github.com/repos/MathieuJonquieres/skyloft-core/releases/latest"


@dataclass(frozen=True)
class Release:
    version: str
    notes: str

    @property
    def page(self) -> str:
        return f"{REPOSITORY}/releases/tag/v{self.version}"


def _fetch(url: str) -> bytes:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "skyloft"}
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=15) as response:
        return response.read()


def latest_release(fetch: Callable[[str], bytes] | None = None) -> Release:
    try:
        data = json.loads((fetch or _fetch)(LATEST))
        version = str(data["tag_name"]).removeprefix("v")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DeployError(
            "update", f"the latest release could not be read ({exc})",
            f"check the network, or name it: skyloft update <version> ({REPOSITORY}/releases)",
        ) from None  # fmt: skip
    if not VERSION.match(version):
        raise DeployError("update", f"version: '{version}' is not a release number",
                          f"see {REPOSITORY}/releases")  # fmt: skip
    return Release(version, str(data.get("body") or "").replace("\r\n", "\n").strip())


def command_source(version: str) -> str:
    return f"skyloft @ {REPOSITORY}/releases/download/v{version}/skyloft-{version}-py3-none-any.whl"


def upgrade_command(
    version: str,
    *,
    prefix: Path | None = None,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> Path | None:
    """Install this release of the command. ``None`` when uv did not install the running one."""
    prefix = prefix or Path(sys.prefix)
    uv = shutil.which("uv") or shutil.which("uv", path=str(Path.home() / ".local" / "bin"))
    if uv is None or not (prefix / "uv-receipt.toml").is_file():
        return None
    argv = [uv, "tool", "install", "--quiet", "--force", "--python", "3.13"]
    done = run([*argv, command_source(version)], capture_output=True, text=True)
    if done.returncode != 0:
        raise DeployError(
            "update", f"the skyloft command was not updated: {(done.stderr or '').strip()[-300:]}",
            f'the core is up to date; later: uv tool install --force "{command_source(version)}"',
        )  # fmt: skip
    return prefix / "bin" / "skyloft"

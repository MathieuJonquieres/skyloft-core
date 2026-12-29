"""Prove the whole deployment path against a real Docker, on a disposable machine.

    uv run python scripts/prove_deployment.py --this-machine-is-disposable

Builds the image, then does what an operator does: ``init``, ``start``, ``doctor``, install a
container module, stop and start it, take a snapshot, update the core from the shell, and
survive an update that never becomes healthy (rollback). Ends on ``ok`` or on the first step
that fails, with the logs. This closes P08-06, P08-07, P08-10 and P08-11.

It refuses a machine that already runs containers: it is meant for the VM or a CI machine,
never for a server in use. Everything it creates is named ``skyloft-proof`` and removed at
the end (``--keep`` leaves it).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
NAME = "proof"  # the compose project is skyloft-proof
# A registry nobody runs: a pull can only fail, never fetch somebody else's image.
IMAGE = "localhost:5999/skyloft-proof"
GOOD, BROKEN = "9000.0.1", "9000.0.2"
MODULE = "container-fake"
SERVICE = f"mod-{MODULE}-app"


class ProofError(Exception):
    pass


def check(condition: object, message: str) -> None:
    if not condition:
        raise ProofError(message)


class Proof:
    def __init__(self, root: Path, port: int, gate: int) -> None:
        self.root = root
        self.port = port
        self.gate = gate
        self.env = {**os.environ, "SKYLOFT_HOME": str(root)}
        for name in ("SKYLOFT_BACKUP_DIR", "SKYLOFT_CACHE_DIR", "SKYLOFT_STATE_DIR"):
            self.env.pop(name, None)

    # -- helpers ---------------------------------------------------------

    def run(
        self,
        *argv: str,
        ok: tuple[int, ...] = (0,),
        stdin: str | None = None,
        cwd: Path | None = None,
    ) -> str:
        done = subprocess.run(
            argv, cwd=cwd or self.root, env=self.env, input=stdin, capture_output=True, text=True
        )
        if done.returncode not in ok:
            said = (done.stdout + done.stderr).strip()
            raise ProofError(f"`{' '.join(argv)}` exited {done.returncode}\n{said}")
        return done.stdout  # stderr carries the core's log lines

    def skyloft(self, *argv: str, ok: tuple[int, ...] = (0,)) -> str:
        return self.run(sys.executable, "-m", "skyloft", *argv, ok=ok)

    def http(
        self, path: str, body: dict | None = None, headers: dict | None = None
    ) -> tuple[int, str]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"content-type": "application/json", **(headers or {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()
        except OSError as error:
            return 0, str(error)

    def until(self, what: str, probe, seconds: float = 60) -> None:
        deadline = time.monotonic() + seconds
        while not probe():
            if time.monotonic() > deadline:
                raise ProofError(f"{what}: not after {seconds:g} s")
            time.sleep(0.5)

    def changes(self) -> list[str]:
        status, body = self.http("/api/system/update")
        check(status == 200, f"/api/system/update answered {status}: {body}")
        return json.loads(body)["deployment"]["changes"]

    def set_image(self, version: str) -> None:
        config = self.root / "skyloft.toml"
        lines = [
            f'image = "{IMAGE}:v{version}"' if line.startswith("image =") else line
            for line in config.read_text().splitlines()
        ]
        config.write_text("\n".join(lines) + "\n")

    def image(self) -> str:
        found = yaml.safe_load((self.root / "compose.yml").read_text())
        return found["services"]["skyloft"]["image"].rsplit(":v", 1)[1]

    def module_answers(self) -> bool:
        return self.http(f"/api/m/{MODULE}/") == (200, f"{MODULE} ok\n")

    # -- steps -----------------------------------------------------------

    def build(self) -> str:
        """Images: this checkout, a later release, and one that never starts."""
        self.run("docker", "build", "-t", f"{IMAGE}:v0", ".", cwd=REPO)
        for version, line in ((GOOD, "LABEL proof=later"), (BROKEN, 'CMD ["false"]')):
            self.run("docker", "build", "-t", f"{IMAGE}:v{version}", "-",
                     stdin=f"FROM {IMAGE}:v0\n{line}\n")  # fmt: skip
        return f"v0, v{GOOD}, v{BROKEN}"

    def init_and_start(self) -> str:
        """init, dry run, start, and a second start that changes nothing."""
        self.skyloft("init", "--name", NAME, "--hostname", "localhost", "--proxy", "none",
                     "--port", str(self.port), "--dir", str(self.root))  # fmt: skip
        self.set_image("0")
        self.skyloft("start", "--dry-run")
        check(not (self.root / "compose.yml").exists(), "a dry run wrote compose.yml")
        started = time.monotonic()
        self.skyloft("start", "--gate", str(self.gate))
        took = time.monotonic() - started
        check(self.http("/api/health")[0] == 200, "the core does not answer after start")
        check(self.changes() == [], f"right after start: {self.changes()}")
        again = self.skyloft("start", "--gate", str(self.gate))
        check("compose.yml: unchanged" in again, f"start is not idempotent:\n{again}")
        return f"healthy in {took:.0f} s"

    def never_public(self) -> str:
        """Published on loopback only; a visitor a tunnel brings from the Internet is refused."""
        found = yaml.safe_load((self.root / "compose.yml").read_text())
        ports = found["services"]["skyloft"]["ports"]
        check(ports == [f"127.0.0.1:{self.port}:8000"], f"published on {ports}")
        status, body = self.http("/api/health", headers={"X-Forwarded-For": "8.8.8.8"})
        check(status == 403 and "private_network_only" in body, f"let in: {status} {body}")
        return "loopback only, public visitor refused"

    def stop_and_status(self) -> str:
        """The whole instance stops, says so, and starts again."""
        check(json.loads(self.skyloft("status", "--json"))["state"] == "running", "not running")
        self.skyloft("stop")
        check(self.http("/api/health")[0] == 0, "the core still answers after stop")
        stopped = json.loads(self.skyloft("status", "--json", ok=(1,)))
        check(stopped["state"] == "stopped", f"after stop: {stopped}")
        self.skyloft("start", "--gate", str(self.gate))
        check(json.loads(self.skyloft("status", "--json"))["state"] == "running", "not back")
        return "running, stopped, running"

    def doctor(self) -> str:
        """No error on a fresh instance (warnings: plain HTTP, no backup yet)."""
        report = json.loads(self.skyloft("doctor", "--json", ok=(0, 1)))
        levels = {item["name"]: item["level"] for item in report["checks"]}
        for name in ("docker", "compose", "deployment"):
            check(levels.get(name) == "ok", f"doctor: {name} is {levels.get(name)}: {report}")
        return ", ".join(f"{name} {level}" for name, level in levels.items())

    def container_module(self) -> str:
        """Install a signed container module: reported, applied by start, served by the core."""
        source = REPO / "tests" / "fixtures" / "modules" / MODULE
        with tempfile.TemporaryDirectory(prefix="skyloft-proof-module-") as tmp:
            key = Path(tmp) / "author.key"
            public = self.skyloft("module", "keygen", "--out", str(key))
            encoded = public.split("public key:")[1].split()[0]
            self.skyloft("trust", "add", "proof-author", encoded)
            self.skyloft("module", "pack", str(source), "--key", str(key), "--out", tmp)
            artifact = next(Path(tmp).glob("*.tar.gz"))
            self.skyloft("module", "install", str(artifact), "--trust", "community")
        waiting = self.changes()
        check(f"service {SERVICE}: not created yet" in waiting, f"not reported: {waiting}")
        self.skyloft("start", "--gate", str(self.gate))
        self.until("the module answers through the core", self.module_answers)
        check(self.changes() == [], f"after start: {self.changes()}")
        return "installed, reported, started, proxied"

    def isolation(self) -> str:
        """What the container really got from Docker."""
        container = self.run("docker", "compose", "ps", "-q", SERVICE).strip()
        found = json.loads(self.run("docker", "inspect", container))[0]
        host, user = found["HostConfig"], found["Config"]["User"]
        check(not any((host.get("PortBindings") or {}).values()), "the module has a host port")
        check(host["ReadonlyRootfs"], "its root filesystem is writable")
        check(not host["Privileged"] and host["NetworkMode"] != "host", "it is privileged")
        check(user.split(":")[0] not in ("", "0", "root"), f"it runs as '{user}'")
        mounts = sorted(mount["Destination"] for mount in found["Mounts"])
        check(mounts == ["/cache", "/state"], f"it mounts {mounts}")
        page = self.root / "state" / "modules" / MODULE / "index.html"
        check(page.stat().st_uid == os.getuid() or os.getuid() == 0, "its files are not ours")
        return f"user {user}, read-only, no host port, mounts {' '.join(mounts)}"

    def stop_and_start(self) -> str:
        """The module stops and starts alone; the core keeps serving."""
        self.skyloft("module", "stop", MODULE)
        status, body = self.http(f"/api/m/{MODULE}/")
        check(status == 502 and "module_unavailable" in body, f"stopped: {status} {body}")
        check(self.http("/api/health")[0] == 200, "the core stopped with the module")
        self.skyloft("module", "start", MODULE)
        self.until("the module answers again", self.module_answers)
        self.skyloft("module", "logs", MODULE, "--tail", "5")
        return "502 while stopped, back after start"

    def backup(self) -> str:
        """A snapshot of the running instance: the module's state in, its cache out."""
        self.skyloft("backup", "now")
        self.skyloft("backup", "verify")
        newest = max((self.root / "backups").glob("skyloft-*.tar.gz"))
        with tarfile.open(newest) as tar:
            names = tar.getnames()
        check(f"state/modules/{MODULE}/index.html" in names, "the module's state is missing")
        check(not any(n.startswith("state/cache") for n in names), "the cache was archived")
        return newest.name

    def update(self) -> str:
        """An admin asks from the shell; the host side does it."""
        status, body = self.http("/api/system/update", {"version": GOOD})
        check(status == 202, f"the request was refused: {status} {body}")
        with updater_units(self) as how:
            if how == "command":
                self.skyloft("update", "--from-request", "--gate", str(self.gate))
            self.until("the update ends", self.update_ended, self.gate + 60)
        check(self.update_state() == "done", f"the update failed: {self.update_steps()}")
        check(self.image() == GOOD, f"running {self.image()}")
        self.until("the module answers after the update", self.module_answers)
        return f"to {GOOD}, through the {how}"

    def rollback(self) -> str:
        """A release that never starts: the image and the state come back."""
        (self.root / "state" / "witness.txt").write_text("before\n")
        self.http("/api/system/update", {"version": BROKEN})
        self.skyloft("update", "--from-request", "--gate", str(min(self.gate, 20)), ok=(1,))
        check(self.update_state() == "rolled_back", f"state: {self.update_state()}")
        check(self.image() == GOOD, f"running {self.image()}")
        check(self.http("/api/health")[0] == 200, "the core is down after the rollback")
        # The state directory was replaced: the module must have the new one, not the old.
        page = self.root / "state" / "modules" / MODULE / "index.html"
        page.write_text(f"{MODULE} ok\n")
        inside = self.run("docker", "compose", "exec", "-T", SERVICE, "stat", "-c", "%i",
                          "/state/index.html").strip()  # fmt: skip
        check(inside == str(page.stat().st_ino), "the module still writes to the old state")
        check((self.root / "state" / "witness.txt").read_text() == "before\n", "state lost")
        self.until("the module answers after the rollback", self.module_answers)
        return f"{BROKEN} never healthy, back on {GOOD}"

    def update_ended(self) -> bool:
        return self.update_state() in ("done", "failed", "rolled_back")

    def update_steps(self) -> str:
        return "; ".join(json.loads((self.root / "update-status.json").read_text())["steps"])

    def update_state(self) -> str:
        path = self.root / "update-status.json"
        return json.loads(path.read_text())["state"] if path.is_file() else "none"

    def uninstall(self) -> str:
        """Its container goes, its state stays."""
        self.skyloft("module", "uninstall", MODULE)
        self.skyloft("start", "--gate", str(self.gate))
        check(SERVICE not in self.run("docker", "compose", "ps", "--services"), "still running")
        check((self.root / "state" / "modules" / MODULE).is_dir(), "its state was deleted")
        self.until("the core forgets it", lambda: self.http(f"/api/m/{MODULE}/")[0] == 404)
        return "container removed, state kept"

    # -- all -------------------------------------------------------------

    STEPS = (
        "build", "init_and_start", "never_public", "stop_and_status", "doctor", "container_module", "isolation", "stop_and_start",
        "backup", "update", "rollback", "uninstall",
    )  # fmt: skip

    def prove(self) -> None:
        for name in self.STEPS:
            print(f"== {name.replace('_', ' ')} ...", flush=True)
            started = time.monotonic()
            result = getattr(self, name)()
            print(f"   ok ({time.monotonic() - started:.0f} s): {result}", flush=True)

    def logs(self) -> str:
        if not (self.root / "compose.yml").is_file():
            return ""
        with contextlib.suppress(ProofError):
            return self.run("docker", "compose", "logs", "--tail", "40")
        return ""

    def clean(self) -> None:
        if (self.root / "compose.yml").is_file():
            with contextlib.suppress(ProofError):
                self.run("docker", "compose", "down", "--volumes", "--timeout", "5")
        for version in (BROKEN, GOOD, "0"):
            with contextlib.suppress(ProofError):
                self.run("docker", "image", "rm", f"{IMAGE}:v{version}", cwd=REPO)


@contextlib.contextmanager
def updater_units(proof: Proof) -> Iterator[str]:
    """Use the real systemd user units when this session has them; yields how it ran."""
    units = ("skyloft-updater.service", "skyloft-updater.path")
    home = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user"
    systemctl = shutil.which("systemctl")
    usable = systemctl is not None and shutil.which("skyloft") is not None
    if usable:
        state = subprocess.run(
            ["systemctl", "--user", "is-system-running"], capture_output=True, text=True
        ).stdout.strip()
        usable = state in ("running", "degraded")
    if not usable or any((home / unit).exists() for unit in units):
        yield "command"
        return
    try:
        for unit in units:
            proof.run("systemctl", "--user", "link", str(proof.root / "systemd" / unit))
        proof.run("systemctl", "--user", "start", units[1])
        yield "systemd units"
    finally:
        for unit in reversed(units):
            subprocess.run(["systemctl", "--user", "disable", "--now", unit], capture_output=True)


def refusal(disposable: bool) -> str | None:
    """Why this machine must not be used, or ``None``."""
    if not disposable:
        return "this starts and removes containers: add --this-machine-is-disposable"
    if shutil.which("docker") is None:
        return "Docker is not installed; `skyloft start` prints the commands"
    found = subprocess.run(["docker", "ps", "-aq"], capture_output=True, text=True)
    if found.returncode != 0:
        return f"Docker does not answer: {found.stderr.strip()}"
    if found.stdout.strip():
        count = len(found.stdout.split())
        return f"{count} container(s) already here: this machine is in use, take the VM"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--this-machine-is-disposable", action="store_true", dest="disposable")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--gate", type=int, default=120, help="seconds to wait for a healthy core")
    parser.add_argument("--keep", action="store_true", help="leave the instance running")
    args = parser.parse_args(argv)
    reason = refusal(args.disposable)
    if reason:
        print(f"refused: {reason}", file=sys.stderr)
        return 2

    root = Path(tempfile.mkdtemp(prefix="skyloft-proof-"))
    proof = Proof(root, args.port, args.gate)
    try:
        proof.prove()
    except ProofError as error:
        print(f"\nFAILED: {error}\n\n{proof.logs()}", file=sys.stderr)
        return 1
    finally:
        if args.keep:
            print(f"kept: {root}")
        else:
            proof.clean()
            shutil.rmtree(root, ignore_errors=True)
    print("\nok: the deployment path works against this Docker")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

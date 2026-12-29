"""A stand-in ``docker`` command that runs the generated Compose file as local processes.

Not a mock of answers: ``up`` really starts the core from the generated ``compose.yml`` (on
its published port, with its environment) and a small web server for a container module, so
``scripts/prove_deployment.py`` can be tried where Docker must not be touched. What it
cannot prove is Docker itself: images, users, mounts, networks. The VM does that.
"""

from __future__ import annotations

import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import yaml

STORE = Path(os.environ["SHIM_STORE"])
SERVER = """
import http.server, os, sys
os.chdir(sys.argv[2])
http.server.test(http.server.SimpleHTTPRequestHandler, port=int(sys.argv[1]), bind="127.0.0.1")
"""


def load() -> dict:
    path = STORE / "store.json"
    return json.loads(path.read_text()) if path.is_file() else {"images": {}, "running": {}}


def save(store: dict) -> None:
    (STORE / "store.json").write_text(json.dumps(store))


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"


def kill(entry: dict) -> None:
    pid = entry.get("pid")
    if not pid or not alive(pid):
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 15
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.02)


def start(name: str, service: dict, root: Path, store: dict) -> int | None:
    log = (STORE / f"{name}.log").open("a")
    options = {"stdout": log, "stderr": log, "start_new_session": True}
    module_port = os.environ["SHIM_MODULE_PORT"]
    if name == "skyloft":
        if store["images"][service["image"]] == "broken":
            return None
        port = service["ports"][0].split(":")[1]
        env = {
            **os.environ, **service["environment"], "SKYLOFT_HOME": str(root),
            "SKYLOFT_PORT": port,
            "SKYLOFT_CONTAINER_UPSTREAMS": json.dumps(
                {"container-fake": f"http://127.0.0.1:{module_port}"}
            ),
        }  # fmt: skip
        argv = [sys.executable, "-m", "skyloft", "serve"]
        return subprocess.Popen(argv, cwd=root, env=env, **options).pid
    state = root / service["volumes"][0].split(":")[0]
    (state / "index.html").write_text("container-fake ok\n")
    return subprocess.Popen([sys.executable, "-c", SERVER, module_port, str(state)], **options).pid


def compose(argv: list[str]) -> int:
    root = Path.cwd()
    if argv[:1] == ["version"]:
        print("2.26.1")
        return 0
    if argv[:1] == ["-f"]:
        argv = argv[2:]
    action, rest = argv[0], argv[1:]
    services = yaml.safe_load((root / "compose.yml").read_text())["services"]
    store = load()
    running = store["running"]
    named = [a for a in rest if a in services or a in running]
    if action == "up":
        for name in set(running) - set(services):  # --remove-orphans
            kill(running.pop(name))
        for name, service in services.items():
            digest = hashlib.sha256(json.dumps(service, sort_keys=True).encode()).hexdigest()
            entry = running.get(name)
            if entry and entry["digest"] == digest and entry["pid"] and alive(entry["pid"]):
                continue  # unchanged: Compose leaves it alone
            if entry:
                kill(entry)
            running[name] = {"digest": digest, "pid": start(name, service, root, store)}
    elif action in ("stop", "down"):
        for name in named or list(running):
            kill(running[name])
            if action == "down":
                running.pop(name)
    elif action == "start":
        for name in named:
            running[name]["pid"] = start(name, services[name], root, store)
    elif action == "ps":
        if "--services" in rest:
            print("\n".join(running))
        elif "-q" in rest:
            print("\n".join(named))
        else:
            for name, entry in running.items():
                state = "running" if entry["pid"] and alive(entry["pid"]) else "exited"
                print(json.dumps({"Service": name, "State": state, "Health": ""}))
    elif action == "logs":
        for name in named or list(running):
            print((STORE / f"{name}.log").read_text())
    elif action == "exec":  # stat -c %i /state/index.html, as the container sees it
        cwd = Path(f"/proc/{running[named[0]]['pid']}/cwd")
        print((cwd / Path(rest[-1]).name).stat().st_ino)
    elif action != "pull":
        raise SystemExit(f"shim: compose {action} is not simulated")
    save(store)
    return 0


def main(argv: list[str]) -> int:
    store = load()
    if argv[0] == "version":
        print("26.1.5")
    elif argv[0] == "compose":
        return compose(argv[1:])
    elif argv[0] == "ps":
        print(os.environ.get("SHIM_OTHERS", ""))
    elif argv[0] == "build":
        broken = "" if argv[-1] != "-" else sys.stdin.read()
        store["images"][argv[argv.index("-t") + 1]] = "broken" if '["false"]' in broken else "ok"
        save(store)
    elif argv[:2] == ["image", "rm"]:
        store["images"].pop(argv[2])
        save(store)
    elif argv[0] == "inspect":  # what the generated file asks Docker for
        service = yaml.safe_load(Path("compose.yml").read_text())["services"][argv[1]]
        print(json.dumps([{
            "Config": {"User": service["user"]},
            "HostConfig": {"PortBindings": {}, "ReadonlyRootfs": service["read_only"],
                           "Privileged": False, "NetworkMode": "skyloft-proof_skyloft"},
            "Mounts": [{"Destination": v.split(":")[1]} for v in service["volumes"]],
        }]))  # fmt: skip
    else:
        raise SystemExit(f"shim: {argv} is not simulated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

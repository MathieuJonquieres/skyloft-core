"""What ``skyloft init`` asks at a terminal: who reaches the instance, HTTPS, backups.

Every answer has an option (``--listen``, ``--proxy``, ``--hostname``, ``--backups``), so a
script never meets a question.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field

import typer

from skyloft.core.private import is_private
from skyloft.deploy import LOOPBACK, Runner

# Containers and virtual machines of this host: nobody connects from there.
INTERNAL = re.compile(r"^(lo|docker|br-|veth|virbr|vmnet|vboxnet|podman|cni|lxc|lxd)")
TAILSCALE = re.compile(r"^tailscale")


@dataclass(frozen=True)
class Network:
    address: str
    interface: str


@dataclass
class Answers:
    listen: str = LOOPBACK
    hostname: str | None = None
    proxy: str = "none"
    backups: str = "backups"
    after: list[str] = field(default_factory=list)  # to run once the instance is up


def private_networks(runner: Runner) -> list[Network]:
    """The private IPv4 addresses other devices can use to reach this machine."""
    done = runner(["ip", "-json", "-4", "addr", "show", "up"])
    try:
        rows = json.loads(done.stdout) if done.returncode == 0 else []
    except ValueError:
        rows = []
    return [
        Network(info["local"], row["ifname"])
        for row in rows
        if row.get("ifname") and not INTERNAL.match(row["ifname"])
        for info in row.get("addr_info", [])
        if is_private(info.get("local", ""))
    ]


def ask(networks: Sequence[Network], port: int) -> Answers:
    answers = Answers()
    typer.echo("Who can reach this instance? Never the Internet. There is no login yet:")
    typer.echo("whoever reaches it owns it.")
    tailscale = any(TAILSCALE.match(n.interface) for n in networks)
    others = [n for n in networks if not TAILSCALE.match(n.interface)]
    choices: list[tuple[str, Network | str | None]] = [("this machine only", None)]
    if tailscale:
        choices.append(("your Tailscale network, with HTTPS", "tailscale"))
    choices += [(f"the network of {n.interface} ({n.address})", n) for n in others]
    for number, (label, _) in enumerate(choices, 1):
        typer.echo(f"  {number}. {label}")
    number = typer.prompt("Choice", default=1, type=int)
    while not 1 <= number <= len(choices):
        typer.echo(f"Error: from 1 to {len(choices)}.")
        number = typer.prompt("Choice", default=1, type=int)
    chosen = choices[number - 1][1]
    if chosen == "tailscale":
        # `tailscale serve` runs on the host, has a real certificate and starts at boot; a
        # port published on the VPN address would fail when Docker starts first.
        answers.after.append(f"tailscale serve --bg {port}")
    elif isinstance(chosen, Network):
        answers.listen = chosen.address
        typer.echo("Without HTTPS, browsers disable the installable app, the clipboard and")
        typer.echo(
            "notifications. With it, each device must trust this instance's certificate once."
        )
        if typer.confirm("HTTPS?", default=False):
            answers.proxy = "caddy"
            typer.echo("A name must lead to that address on every device (router or hosts file).")
            name = typer.prompt("Name, e.g. sky.lan", default=chosen.address)
            answers.hostname = name.strip().lower()
            answers.after.append(
                "docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .   "
                "# the certificate to trust on each device"
            )
    answers.backups = typer.prompt("Backups folder (another disk is safer)", default="backups")
    return answers

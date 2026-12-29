"""P08-14: what `skyloft init` asks at a terminal."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from skyloft.cli import app
from skyloft.deploy import load_config
from skyloft.questions import Network, private_networks


def ip_rows(**interfaces: str) -> str:
    return json.dumps(
        [{"ifname": name, "addr_info": [{"local": a}]} for name, a in interfaces.items()]
    )


def runner_for(out: str, code: int = 0):
    return lambda argv, *, cwd=None: subprocess.CompletedProcess(argv, code, out, "")


@pytest.fixture
def machine(monkeypatch) -> None:
    rows = ip_rows(lo="127.0.0.1", eno1="192.168.1.20", docker0="172.17.0.1",
                   tailscale0="100.101.102.103", ppp0="8.8.8.8")  # fmt: skip
    monkeypatch.setattr("skyloft.deploy.system_runner", runner_for(rows))


def init(root: Path, answers: str, *options: str):
    return CliRunner().invoke(app, ["init", "--ask", "--dir", str(root), *options], input=answers)


def test_only_addresses_others_can_use_are_offered(machine) -> None:
    from skyloft.deploy import system_runner

    assert private_networks(system_runner) == [
        Network("192.168.1.20", "eno1"), Network("100.101.102.103", "tailscale0")
    ]  # fmt: skip
    assert private_networks(runner_for("", 127)) == []  # no `ip` command
    assert private_networks(runner_for("not json")) == []


def test_enter_everywhere_is_the_safe_choice(machine, tmp_path: Path) -> None:
    done = init(tmp_path, "\n\n")
    assert done.exit_code == 0, done.output
    assert "Never the Internet" in done.output and "8.8.8.8" not in done.output
    config = load_config(tmp_path)
    assert (config.listen, config.hostname, config.proxy) == ("127.0.0.1", "localhost", "none")


def test_tailscale_stays_on_loopback_and_names_the_command(machine, tmp_path: Path) -> None:
    done = init(tmp_path, "2\n\n", "--port", "8010")
    assert done.exit_code == 0, done.output
    assert load_config(tmp_path).listen == "127.0.0.1"
    assert "then: tailscale serve --bg 8010" in done.output


def test_the_lan_with_and_without_https(machine, tmp_path: Path) -> None:
    plain = init(tmp_path / "a", "3\nn\nbackups\n")
    config = load_config(tmp_path / "a")
    assert plain.exit_code == 0 and config.url == "http://192.168.1.20:8000"
    secure = init(tmp_path / "b", "3\ny\nSky.lan\nbackups\n")
    config = load_config(tmp_path / "b")
    assert secure.exit_code == 0, secure.output
    assert config.url == "https://sky.lan" and config.listen == "192.168.1.20"
    assert "root.crt" in secure.output


def test_a_wrong_choice_is_asked_again(machine, tmp_path: Path) -> None:
    assert init(tmp_path, "9\nx\n1\n\n").exit_code == 0


def test_a_script_is_never_asked(machine, tmp_path: Path) -> None:
    done = CliRunner().invoke(app, ["init", "--dir", str(tmp_path), "--image", "skyloft:local"])
    assert done.exit_code == 0 and "Choice" not in done.output
    assert load_config(tmp_path).image == "skyloft:local"

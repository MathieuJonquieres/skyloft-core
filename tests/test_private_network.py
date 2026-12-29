"""P07-09, ADR-016: the instance is never public."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

import skyloft.deploy as deploy
from skyloft.app import create_app
from skyloft.cli import app as cli
from skyloft.core.doctor import check_exposure
from skyloft.core.private import is_private, known_host
from skyloft.deploy import COMPOSE, DeployError, init_instance, load_config, start_instance
from skyloft.exit_codes import ExitCode
from tests.helpers import modules_root, settings_for
from tests.test_deploy import FakeDocker

PUBLIC = ["8.8.8.8", "203.0.113.9", "2001:4860:4860::8888", "::ffff:8.8.8.8", "0.0.0.0"]
LAN = ["127.0.0.1", "192.168.1.20", "10.1.2.3", "172.20.0.4", "100.101.102.103", "::1",
       "fd7a:115c:a1e0::1", "fe80::1%eth0", "::ffff:192.168.1.5"]  # fmt: skip


@pytest.fixture
def core(tmp_path: Path):
    settings = settings_for(tmp_path, modules_root(tmp_path))
    settings.hostname = "sky.example.org"
    return create_app(settings)


def test_private_means_loopback_lan_or_vpn() -> None:
    assert all(is_private(a) for a in LAN)
    assert not any(is_private(a) for a in PUBLIC)
    assert is_private("testclient") is None


@pytest.mark.parametrize("address", PUBLIC)
def test_a_visitor_from_the_internet_is_refused(core, address: str) -> None:
    direct = TestClient(core, client=(address, 1)).get("/api/health")
    assert direct.status_code == 403 and direct.json()["code"] == "private_network_only"
    assert direct.headers["x-content-type-options"] == "nosniff"
    # Through a tunnel or a proxy on the host: the header names the visitor.
    tunnel = TestClient(core, client=("127.0.0.1", 1))
    for path in ("/", "/api/health", "/api/shell/tabs", "/api/m/any/share/token"):
        assert tunnel.get(path, headers={"X-Forwarded-For": address}).status_code == 403


@pytest.mark.parametrize("address", LAN)
def test_the_private_network_is_served(core, address: str) -> None:
    assert TestClient(core, client=(address, 1)).get("/api/health").status_code == 200


def test_a_foreign_domain_pointed_at_the_instance_is_refused(core) -> None:
    client = TestClient(core)
    for host in ("evil.example", "evil.example:8000", "8.8.8.8", "sky.example.org.evil.example"):
        refused = client.get("/api/system/info", headers={"Host": host})
        assert refused.status_code == 403 and refused.json()["code"] == "unknown_host", host
    for host in ("sky.example.org", "SKY.example.org:443", "192.168.1.20:8000", "[fd00::1]:8000",
                 "nas", "nas.lan", "sky.net" + ".ts.net", "localhost:8000"):  # fmt: skip
        assert client.get("/api/health", headers={"Host": host}).status_code == 200, host
    assert not known_host("example.org", None)


def test_another_site_cannot_change_anything(core) -> None:
    client = TestClient(core)
    update = "/api/system/jobs/none/cancel"
    for origin in ("https://evil.example", "null", "http://192.168.1.66"):
        refused = client.post(update, headers={"Origin": origin})
        assert refused.status_code == 403 and refused.json()["code"] == "cross_site", origin
    ours = {"Origin": "http://192.168.1.20:8000", "Host": "192.168.1.20:8000"}
    assert client.post(update, headers=ours).status_code == 404  # reached the route
    named = {"Origin": "https://sky.example.org", "Host": "127.0.0.1:8000"}
    assert client.post(update, headers=named).status_code == 404  # HTTPS made on the host
    assert client.post(update).status_code == 404  # not a browser


def test_another_site_cannot_open_a_socket(core) -> None:
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        TestClient(core).websocket_connect("/any", headers={"Origin": "https://evil.example"}),
    ):
        pass
    assert closed.value.code == 1008


def test_the_name_comes_from_the_deployment(tmp_path: Path) -> None:
    init_instance(tmp_path, name="home", hostname="sky.example.org")
    app = create_app(settings_for(tmp_path, tmp_path / "modules"))
    assert TestClient(app).get("/", headers={"Host": "sky.example.org"}).status_code == 200


# -- deployment ---------------------------------------------------------------------------


def ports(root: Path, service: str = "skyloft") -> list[str]:
    return yaml.safe_load((root / COMPOSE).read_text())["services"][service]["ports"]


def up(root: Path) -> None:
    start_instance(root, runner=FakeDocker(), probe=lambda _url: True, uid=1000, gid=1000)


def test_by_default_only_this_machine_answers(tmp_path: Path) -> None:
    report = init_instance(tmp_path, name="home")
    assert not any("no login" in w for w in report.warnings)
    up(tmp_path)
    assert ports(tmp_path) == ["127.0.0.1:8000:8000"]
    assert load_config(tmp_path).hostname == "localhost"


def test_a_private_address_is_published_beside_loopback(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(deploy, "own_address", lambda _a: True)
    report = init_instance(tmp_path, name="home", listen="192.168.1.20")
    assert any("no login yet" in w for w in report.warnings)
    up(tmp_path)
    assert ports(tmp_path) == ["127.0.0.1:8000:8000", "192.168.1.20:8000:8000"]
    config = load_config(tmp_path)
    assert config.url == "http://192.168.1.20:8000" and config.hostname == "192.168.1.20"
    # Behind Caddy, the core itself is not on the network.
    init_instance(tmp_path, name="home", listen="192.168.1.20", proxy="caddy")
    up(tmp_path)
    assert ports(tmp_path) == ["127.0.0.1:8000:8000"]
    assert "192.168.1.20:443:443" in ports(tmp_path, "caddy")
    assert "tls internal" in (tmp_path / "Caddyfile").read_text()


@pytest.mark.parametrize("address", [*PUBLIC, "::", "sky.lan", ""])
def test_a_public_listen_address_is_refused(tmp_path: Path, address: str) -> None:
    with pytest.raises(DeployError, match="never public"):
        init_instance(tmp_path, name="home", listen=address)
    init_instance(tmp_path, name="home")
    path = tmp_path / "skyloft.toml"  # nor by editing the file
    path.write_text(path.read_text().replace('listen = "127.0.0.1"', f'listen = "{address}"'))
    with pytest.raises(DeployError, match="never public"):
        up(tmp_path)


def test_a_name_leading_to_the_internet_stops_start(tmp_path: Path, monkeypatch) -> None:
    init_instance(tmp_path, name="home", hostname="sky.example.org")
    monkeypatch.setattr(deploy, "resolve_host", lambda _n: ["8.8.8.8", "192.168.1.20"])
    with pytest.raises(DeployError, match=r"leads to a public address \(8\.8\.8\.8\)"):
        up(tmp_path)
    assert not (tmp_path / COMPOSE).exists()
    assert check_exposure(tmp_path).level == "error"
    monkeypatch.setattr(deploy, "resolve_host", lambda _n: ["192.168.1.20"])
    up(tmp_path)
    assert check_exposure(tmp_path).level == "ok"


def test_an_address_of_another_machine_is_explained(tmp_path: Path) -> None:
    init_instance(tmp_path, name="home", listen="100.101.102.103")
    with pytest.raises(DeployError, match="is not an address of this machine"):
        up(tmp_path)


def test_another_name_recreates_caddy(tmp_path: Path) -> None:
    def label() -> str:
        services = yaml.safe_load((tmp_path / COMPOSE).read_text())["services"]
        return services["caddy"]["labels"]["org.skyloft.caddyfile"]

    init_instance(tmp_path, name="home", hostname="sky.lan", proxy="caddy")
    up(tmp_path)
    before = label()
    up(tmp_path)
    assert label() == before
    init_instance(tmp_path, name="home", hostname="hub.lan", proxy="caddy", change_hostname=True)
    assert deploy.deployment_state(tmp_path).changes == ["Caddyfile: changed"]
    up(tmp_path)
    assert label() != before


def test_init_keeps_the_name_when_none_is_given(tmp_path: Path) -> None:
    init_instance(tmp_path, name="home", hostname="sky.lan")
    init_instance(tmp_path, name="home", port=8002)
    assert load_config(tmp_path).hostname == "sky.lan"


def test_serve_refuses_a_public_address(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SKYLOFT_HOME", str(tmp_path))
    result = CliRunner().invoke(cli, ["serve", "--host", "8.8.8.8"])
    assert result.exit_code == ExitCode.USAGE and "never public" in result.output

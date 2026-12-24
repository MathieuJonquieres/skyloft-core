"""P10-02: the SSRF guard modules call before fetching a URL for someone."""

from __future__ import annotations

import pytest

from skyloft.sdk import UnsafeUrl, check_url

DNS = {
    "example.org": ["93.184.215.14"],
    "metadata.evil": ["169.254.169.254"],
    "rebind.evil": ["93.184.215.14", "127.0.0.1"],
    "nas.home": ["192.168.1.20"],
    "v6.example": ["2606:4700::1111"],
}


def fake(host: str) -> list[str]:
    if host not in DNS:
        raise OSError("NXDOMAIN")
    return DNS[host]


@pytest.mark.parametrize(
    "url", ["https://example.org/x", "http://93.184.215.14/", "wss://v6.example/s"]
)
def test_public_destinations_pass(url: str) -> None:
    assert check_url(url, resolve=fake)


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("http://127.0.0.1:8000/api/system/info", "not public"),
        ("http://[::1]/", "not public"),
        ("http://169.254.169.254/latest", "not public"),
        ("https://metadata.evil/", "resolves to 169.254.169.254"),
        ("https://rebind.evil/", "resolves to 127.0.0.1"),
        ("http://10.1.2.3/", "not public"),
        ("http://0.0.0.0/", "never a destination"),
        ("http://224.0.0.1/", "never a destination"),
        ("file:///etc/passwd", "scheme 'file'"),
        ("gopher://example.org/", "scheme 'gopher'"),
        ("http:///nohost", "no host"),
        ("https://nowhere.invalid/", "does not resolve"),
    ],
)
def test_internal_destinations_are_refused(url: str, reason: str) -> None:
    with pytest.raises(UnsafeUrl) as exc:
        check_url(url, resolve=fake)
    assert reason in str(exc.value) and "hint:" in str(exc.value)


def test_declared_exceptions_by_host_or_network() -> None:
    with pytest.raises(UnsafeUrl):
        check_url("http://nas.home/", resolve=fake)
    assert check_url("http://nas.home/", allow=["nas.home"], resolve=fake) == ["192.168.1.20"]
    assert check_url("http://nas.home/", allow=["192.168.1.0/24"], resolve=fake)
    with pytest.raises(UnsafeUrl):
        check_url("http://nas.home/", allow=["192.168.2.0/24"], resolve=fake)

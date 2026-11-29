"""Tests for Tor discovery/installation helpers and torrc generation."""

from __future__ import annotations

import hashlib
import io
import sys
import tarfile
import types
from pathlib import Path

import httpx
import pytest

from opencode_unlimited.egress import tor_installer as ti
from opencode_unlimited.egress.tor_manager import TorManager, _build_torrc

# Trimmed copy of the real link format on https://download.torproject.org/tor/
PAGE = """
<a href="https://dist.torproject.org/torbrowser/16.0.3/tor-expert-bundle-windows-x86_64-16.0.3.tar.gz">Download</a>
<a href="https://dist.torproject.org/torbrowser/16.0.3/tor-expert-bundle-windows-x86_64-16.0.3.tar.gz.asc">Sig</a>
<a href="https://dist.torproject.org/torbrowser/16.0a14/tor-expert-bundle-windows-x86_64-16.0a14.tar.gz">Download</a>
<a href="https://dist.torproject.org/torbrowser/15.0.9/tor-expert-bundle-windows-x86_64-15.0.9.tar.gz">Download</a>
<a href="https://dist.torproject.org/torbrowser/16.0.3/tor-expert-bundle-linux-x86_64-16.0.3.tar.gz">Download</a>
"""


def test_parse_latest_stable_skips_alpha_and_signatures() -> None:
    assert ti.parse_latest_stable(PAGE, "windows-x86_64") == (
        "16.0.3",
        "https://dist.torproject.org/torbrowser/16.0.3/tor-expert-bundle-windows-x86_64-16.0.3.tar.gz",
    )
    assert ti.parse_latest_stable(PAGE, "macos-aarch64") is None


def test_version_ordering_is_numeric() -> None:
    page = PAGE.replace("15.0.9", "16.0.10")
    assert ti.parse_latest_stable(page, "windows-x86_64")[0] == "16.0.10"  # type: ignore[index]


def test_parse_checksum() -> None:
    digest = "b" * 64
    sums = f"{'a' * 64}  other.tar.gz\n{digest}  tor-expert-bundle-windows-x86_64-16.0.3.tar.gz\n"
    assert ti.parse_checksum(sums, "tor-expert-bundle-windows-x86_64-16.0.3.tar.gz") == digest
    assert ti.parse_checksum(sums, "missing.tar.gz") is None


def test_path_contains_is_case_and_slash_insensitive() -> None:
    sep = ";" if sys.platform == "win32" else ":"
    value = sep.join(["C:\\A", "C:\\Tools\\Tor\\", "D:\\x"]) if sys.platform == "win32" else "/a:/opt/tor/:/b"
    target = "c:\\tools\\tor" if sys.platform == "win32" else "/opt/tor"
    assert ti.path_contains(value, target)
    assert not ti.path_contains(value, "C:\\Tools" if sys.platform == "win32" else "/opt")


# ---------------------------------------------------------------------------
# install_tor_bundle against a fake dist server
# ---------------------------------------------------------------------------


def _fake_bundle(binary_name: str, extra: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        files = {f"tor/{binary_name}": b"fake-tor", "data/geoip": b"geo", **(extra or {})}
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _client(bundle: bytes, digest: str) -> httpx.Client:
    plat = ti.bundle_platform() or "windows-x86_64"
    name = f"tor-expert-bundle-{plat}-16.0.3.tar.gz"
    url = f"https://dist.torproject.org/torbrowser/16.0.3/{name}"

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == ti.TOR_DOWNLOAD_PAGE:
            return httpx.Response(200, text=f'<a href="{url}">x</a>')
        if str(request.url).endswith(ti.CHECKSUM_FILE):
            return httpx.Response(200, text=f"{digest}  {name}\n")
        if str(request.url) == url:
            return httpx.Response(200, content=bundle)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


needs_bundle_platform = pytest.mark.skipif(
    ti.bundle_platform() is None, reason="no expert bundle for this platform"
)


@needs_bundle_platform
def test_install_tor_bundle_verifies_and_extracts(tmp_path: Path) -> None:
    bundle = _fake_bundle(ti._BINARY)
    binary = ti.install_tor_bundle(
        tmp_path, client=_client(bundle, hashlib.sha256(bundle).hexdigest())
    )
    assert binary == tmp_path / "tor" / ti._BINARY
    assert binary.read_bytes() == b"fake-tor"
    assert (tmp_path / "VERSION").read_text() == "16.0.3"


@needs_bundle_platform
def test_install_tor_bundle_rejects_checksum_mismatch(tmp_path: Path) -> None:
    bundle = _fake_bundle(ti._BINARY)
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        ti.install_tor_bundle(tmp_path, client=_client(bundle, "0" * 64))
    assert not (tmp_path / "tor").exists()


@needs_bundle_platform
def test_install_tor_bundle_rejects_path_traversal(tmp_path: Path) -> None:
    dest = tmp_path / "dest"
    bundle = _fake_bundle(ti._BINARY, {"../evil.txt": b"x"})
    with pytest.raises((tarfile.TarError, RuntimeError)):
        ti.install_tor_bundle(dest, client=_client(bundle, hashlib.sha256(bundle).hexdigest()))
    assert not (tmp_path / "evil.txt").exists()


# ---------------------------------------------------------------------------
# Windows user PATH editing (fake winreg, never touches the real registry)
# ---------------------------------------------------------------------------


class _FakeWinreg(types.ModuleType):
    HKEY_CURRENT_USER = object()
    KEY_READ = 1
    KEY_WRITE = 2
    REG_SZ = 1
    REG_EXPAND_SZ = 2

    def __init__(self, value: str | None, kind: int = 2) -> None:
        super().__init__("winreg")
        self.store: dict[str, tuple[str, int]] = {} if value is None else {"Path": (value, kind)}

    def OpenKey(self, *a, **k):  # noqa: N802
        reg = self

        class _Key:
            def __enter__(self):
                return reg

            def __exit__(self, *exc):
                return False

        return _Key()

    def QueryValueEx(self, key, name):  # noqa: N802
        if name not in self.store:
            raise FileNotFoundError(name)
        return self.store[name]

    def SetValueEx(self, key, name, reserved, kind, value):  # noqa: N802
        self.store[name] = (value, kind)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PATH logic")
@pytest.mark.parametrize("initial", [None, "", "C:\\Windows", "C:\\Windows;"])
def test_add_to_user_path_appends_once(monkeypatch: pytest.MonkeyPatch, initial: str | None) -> None:
    fake = _FakeWinreg(initial)
    monkeypatch.setitem(sys.modules, "winreg", fake)
    monkeypatch.setattr(ti, "_broadcast_environment_change", lambda: None)
    monkeypatch.setenv("PATH", "C:\\Windows")
    target = "C:\\Users\\Jane Doe\\AppData\\Local\\opencode-unlimited\\tor\\tor"

    assert ti.add_to_user_path(target) is True
    value, kind = fake.store["Path"]
    assert value.split(";")[-1] == target
    assert ";;" not in value
    assert kind == _FakeWinreg.REG_EXPAND_SZ  # registry type preserved
    if initial:
        assert value.startswith("C:\\Windows")

    # Second call is a no-op, even with different casing / trailing slash.
    assert ti.add_to_user_path(target.upper() + "\\") is False
    assert fake.store["Path"][0] == value
    assert target in __import__("os").environ["PATH"]


# ---------------------------------------------------------------------------
# torrc / TorManager
# ---------------------------------------------------------------------------


def test_torrc_quotes_paths_with_spaces(tmp_path: Path) -> None:
    """Regression: unquoted DataDirectory broke on profiles like 'C:\\Users\\MITHUN GOWDA'."""
    data = Path("C:\\Users\\Jane Doe\\tor-data")
    geo = tmp_path / "data"
    geo.mkdir()
    (geo / "geoip").write_text("")
    torrc = _build_torrc(data, 9050, 9051, geoip_dir=geo)
    assert 'DataDirectory "C:\\\\Users\\\\Jane Doe\\\\tor-data"' in torrc
    assert "SocksPort 127.0.0.1:9050" in torrc
    assert "GeoIPFile " in torrc


async def test_tor_manager_reuses_existing_socks(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    async def handle(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        await r.readexactly(3)
        w.write(b"\x05\x00")
        await w.drain()
        w.close()

    srv = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    tm = TorManager(socks_port=port)
    tm._binary = None  # even without a binary, an existing Tor is reused
    try:
        assert await tm.start() is True
        assert tm.external is True
        assert tm._process is None
    finally:
        srv.close()


async def test_tor_manager_without_binary_returns_false(tmp_path: Path) -> None:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    tm = TorManager(socks_port=free, data_dir=tmp_path)
    tm._binary = None
    import opencode_unlimited.egress.tor_manager as tmod

    orig = tmod.find_tor_binary
    tmod.find_tor_binary = lambda: None  # type: ignore[assignment]
    try:
        assert await tm.start() is False
    finally:
        tmod.find_tor_binary = orig  # type: ignore[assignment]

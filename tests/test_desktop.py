"""The desktop app's window tracking (icc_profiler/desktop.py)."""
from __future__ import annotations

import socket

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from icc_profiler import desktop


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(desktop.time, "monotonic", lambda: now[0])
    return now


def test_not_closed_before_any_page(clock):
    assert not desktop.Pages().all_closed()


def test_goodbye_then_grace(clock):
    pages = desktop.Pages()
    pages.beat("a")
    assert not pages.all_closed()
    pages.goodbye("a")
    assert not pages.all_closed()  # a navigation brings the next page in a moment
    clock[0] += desktop.GOODBYE_GRACE_S + 1
    assert pages.all_closed()


def test_navigation_keeps_it_open(clock):
    pages = desktop.Pages()
    pages.beat("a")
    pages.goodbye("a")
    pages.beat("b")
    clock[0] += desktop.GOODBYE_GRACE_S + 1
    assert not pages.all_closed()


def test_vanished_page_times_out(clock):
    pages = desktop.Pages()
    pages.beat("a")
    clock[0] += desktop.HEARTBEAT_TIMEOUT_S - 1
    assert not pages.all_closed()  # minimized windows beat only about once a minute
    clock[0] += 2
    assert pages.all_closed()


def test_routes():
    app = FastAPI()
    pages = desktop.Pages()
    desktop.add_desktop_routes(app, pages)
    client = TestClient(app)
    assert client.get("/__desktop/ping").json() == {"app": "icc_profiler", "token": desktop.TOKEN}
    assert client.post("/__desktop/beat/x1").status_code == 204
    assert pages.ever_opened.is_set()
    assert client.post("/__desktop/bye/x1").status_code == 204


def test_listen_socket_falls_back_when_taken():
    with desktop.listen_socket(0) as first:
        first.listen()  # the engine listens on it
        port = first.getsockname()[1]
        assert first.getsockname()[0] == "127.0.0.1"
        with pytest.raises(OSError):
            desktop.listen_socket(port)


def test_preferred_port_taken_gives_another(monkeypatch):
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    monkeypatch.setattr(desktop, "PREFERRED_PORT", blocker.getsockname()[1])
    with blocker, desktop.listen_socket(0) as sock:
        assert sock.getsockname()[1] != blocker.getsockname()[1]


def test_install_menu_entry(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("ICC_LAUNCHER", "/media/usb/ICC Profiler/Start_Linux.sh")
    text = desktop.install_menu_entry().read_text()
    assert 'Exec=bash "/media/usb/ICC Profiler/Start_Linux.sh"' in text
    assert "Path=/media/usb/ICC Profiler" in text

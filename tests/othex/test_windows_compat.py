"""Windows: no os.fchmod, no Unix permission bits, COM ports for serial.

These run on any system by making this one look like Windows for a moment
(os.name, a missing os.fchmod, platform.system). The real Windows run is the
windows-latest CI job.
"""

from __future__ import annotations

import json
import logging
import os
import stat

import pytest

from app import radio
from app.othex import meshpic
from app.othex.bot import llm


@pytest.fixture
def state_file(tmp_path, monkeypatch):
    path = tmp_path / "cfg" / "meshpic-session.json"
    monkeypatch.setenv("MESHCORE_OTHEX_MESHPIC_STATE", str(path))
    # built once here: pathlib picks the Windows flavour for new paths while
    # os.name says "nt", which this system cannot make
    monkeypatch.setattr(meshpic, "state_path", lambda: path)
    return path


def test_cookie_save_works_without_fchmod(state_file, monkeypatch):
    monkeypatch.delattr(os, "fchmod", raising=False)
    meshpic._save_cookie("abc.def")
    assert json.loads(state_file.read_text())["cookie"] == "abc.def"
    assert not state_file.with_name(state_file.name + ".tmp").exists()
    assert meshpic._load_cookie() == "abc.def"


def test_cookie_load_skips_the_mode_check_on_windows(state_file, monkeypatch, caplog):
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps({"cookie": "abc.def"}))
    os.chmod(state_file, 0o644)
    before = stat.S_IMODE(state_file.stat().st_mode)  # Windows reports 0o666
    with caplog.at_level(logging.WARNING), monkeypatch.context() as m:
        m.setattr(os, "name", "nt")
        value = meshpic._load_cookie()
    assert value == "abc.def"
    assert stat.S_IMODE(state_file.stat().st_mode) == before  # left alone
    assert not [r for r in caplog.records if "meshpic" in r.getMessage()]


def test_cookie_load_still_fixes_the_mode_elsewhere(state_file):
    state_file.parent.mkdir(parents=True)
    state_file.write_text(json.dumps({"cookie": "abc.def"}))
    os.chmod(state_file, 0o644)
    if os.name == "nt":
        pytest.skip("Windows has no Unix file modes")
    assert meshpic._load_cookie() == "abc.def"
    assert stat.S_IMODE(state_file.stat().st_mode) == 0o600


def test_key_file_mode_warning_is_skipped_on_windows(tmp_path, monkeypatch, caplog):
    key = tmp_path / "bot.key"
    key.write_bytes(b"sk-win\n")
    os.chmod(key, 0o644)
    llm._mode_warned.clear()
    with caplog.at_level(logging.WARNING), monkeypatch.context() as m:
        m.setattr(os, "name", "nt")
        data = llm._read_key_bytes(str(key))
    assert data == b"sk-win\n"
    assert not [r for r in caplog.records if "chmod 600" in r.getMessage()]


def test_serial_ports_on_windows_are_com_ports(monkeypatch):
    from serial.tools import list_ports

    class Port:
        def __init__(self, device: str) -> None:
            self.device = device

    monkeypatch.setattr(radio.platform, "system", lambda: "Windows")
    monkeypatch.setattr(list_ports, "comports", lambda: [Port("COM7"), Port("COM3")])
    assert radio.detect_serial_devices() == ["COM3", "COM7"]

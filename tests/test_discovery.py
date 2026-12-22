import json
import os
import subprocess
import sys

import pytest
from fake_lynx import TOKEN

from lynx_mcp import discovery
from lynx_mcp.errors import LynxError

RECORD = {
    "protocol": "lynx-control/1",
    "host": "127.0.0.1",
    "port": 50000,
    "pid": os.getpid(),
    "token": TOKEN,
    "appVersion": "0.1.34",
}


def write(path, private=True, **changes):
    path.write_text(json.dumps({**RECORD, **changes}), encoding="utf-8")
    if not private:
        return path
    if sys.platform == "win32":
        account = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
        subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{account}:F"], capture_output=True, check=True
        )
    else:
        path.chmod(0o600)
    return path


def test_private_record_is_accepted(tmp_path):
    record = discovery.load(write(tmp_path / "connection.json"))
    assert (record.port, record.token) == (50000, TOKEN)
    assert TOKEN not in repr(record)


def test_shared_record_is_refused(tmp_path):
    path = write(tmp_path / "connection.json", private=False)
    if sys.platform != "win32":
        path.chmod(0o644)
    with pytest.raises(LynxError, match="private to the current user"):
        discovery.load(path)


@pytest.mark.parametrize(
    "changes", [{"protocol": "lynx-control/2"}, {"host": "0.0.0.0"}, {"port": True}, {"pid": 0}, {"token": "ABC"}]
)
def test_incompatible_record_is_refused_without_leaking(tmp_path, changes):
    with pytest.raises(LynxError, match="rejected") as caught:
        discovery.load(write(tmp_path / "connection.json", **changes))
    assert TOKEN not in str(caught.value)


def test_absent_record_explains_how_to_enable(tmp_path, monkeypatch):
    monkeypatch.setenv("LYNX_CONTROL_DISCOVERY", str(tmp_path / "absent.json"))
    with pytest.raises(LynxError, match="Remote API") as caught:
        discovery.find()
    assert caught.value.code == "not_running"


def test_record_of_another_process_is_ignored(tmp_path, monkeypatch):
    # Le pid est celui de pytest : vivant, mais ce n'est pas LYNX.
    if sys.platform != "win32":
        pytest.skip("le nom du processus n'est vérifié que sous Windows")
    monkeypatch.setenv("LYNX_CONTROL_DISCOVERY", str(write(tmp_path / "connection.json")))
    with pytest.raises(LynxError) as caught:
        discovery.find()
    assert caught.value.code == "not_running"


def test_store_build_folder_is_searched(tmp_path, monkeypatch):
    if sys.platform != "win32":
        pytest.skip("propre à la version Microsoft Store")
    package = tmp_path / "Packages" / "KA1WARE.LYNXSHARE_abc"
    package.mkdir(parents=True)
    monkeypatch.delenv("LYNX_CONTROL_DISCOVERY", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    expected = package / "LocalCache" / "Roaming" / "LYNX" / "control" / "connection.json"
    assert expected in discovery.candidate_paths()

import pytest
from fake_lynx import TOKEN

from lynx_mcp.client import LynxClient
from lynx_mcp.discovery import Discovery
from lynx_mcp.errors import LynxError


def test_read_after_mutual_authentication(lynx):
    assert LynxClient(lynx.discovery).call("status")["bpm"] == 130.0


def test_impostor_receives_neither_proof_nor_request(lynx):
    lynx.wrong_proof = True
    with pytest.raises(LynxError) as caught:
        LynxClient(lynx.discovery).call("tempo.set", {"bpm": 90})
    assert caught.value.code == "authentication"
    assert not caught.value.uncertain
    assert [frame.get("type") for frame in lynx.frames] == ["hello"]


def test_lost_write_response_is_uncertain_and_never_resent(lynx):
    lynx.drop_response = True
    with pytest.raises(LynxError) as caught:
        LynxClient(lynx.discovery).call("tempo.set", {"bpm": 90})
    assert caught.value.uncertain
    assert len(lynx.requests) == 1


def test_lost_read_response_is_not_uncertain(lynx):
    lynx.drop_response = True
    with pytest.raises(LynxError) as caught:
        LynxClient(lynx.discovery).call("status")
    assert not caught.value.uncertain


def test_connection_refused_sends_nothing(lynx):
    record = lynx.discovery()
    lynx.close()
    with pytest.raises(LynxError) as caught:
        LynxClient(lambda: record).call("tempo.set", {"bpm": 90})
    assert caught.value.code == "connection"
    assert not caught.value.uncertain


def test_oversized_request_is_refused_locally(lynx):
    with pytest.raises(LynxError) as caught:
        LynxClient(lynx.discovery).call("pattern.set", {"name": "x" * 1024 * 1024})
    assert caught.value.code == "limit"
    assert lynx.frames == []


def test_token_never_travels_nor_shows(lynx):
    LynxClient(lynx.discovery).call("status")
    assert TOKEN not in repr(lynx.discovery())
    assert TOKEN not in repr(lynx.frames)
    assert isinstance(lynx.discovery(), Discovery)

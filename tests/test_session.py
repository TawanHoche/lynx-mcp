import pytest

from lynx_mcp.errors import LynxError


def test_write_requires_an_observed_guard(lynx, session):
    with pytest.raises(LynxError, match="Unknown or expired guard"):
        session.write("tempo.set", {"bpm": 90}, "r7-0000000000")
    assert lynx.requests == []


def test_write_carries_the_observed_identity(lynx, session):
    guard = session.read("status")["guard"]
    session.write("tempo.set", {"bpm": 90}, guard)
    assert lynx.requests[-1]["args"] == {
        "bpm": 90,
        "expectedProjectId": lynx.project_id,
        "expectedEpoch": lynx.epoch,
        "expectedRevision": 7,
    }


def test_user_edit_in_between_refuses_the_write_and_expires_guards(lynx, session):
    guard = session.read("status")["guard"]
    lynx.user_edit()
    with pytest.raises(LynxError) as caught:
        session.write("tempo.set", {"bpm": 90}, guard)
    assert caught.value.code == "changed"
    with pytest.raises(LynxError, match="Unknown or expired guard"):
        session.write("tempo.set", {"bpm": 90}, guard)
    assert lynx.bpm == 131.0


def test_uncertain_write_forces_a_new_read(lynx, session):
    guard = session.read("status")["guard"]
    lynx.drop_response = True
    with pytest.raises(LynxError) as caught:
        session.write("tempo.set", {"bpm": 90}, guard)
    assert caught.value.uncertain
    lynx.drop_response = False
    with pytest.raises(LynxError, match="Unknown or expired guard"):
        session.write("tempo.set", {"bpm": 91}, guard)
    assert session.read("status")["bpm"] == 90


def test_undo_then_redo_own_step(lynx, session):
    guard = session.read("status")["guard"]
    guard = session.write("tempo.set", {"bpm": 90}, guard)["guard"]
    guard = session.travel("history.undo", guard, False)["guard"]
    assert lynx.bpm == 130.0
    guard = session.travel("history.redo", guard, False)["guard"]
    assert lynx.bpm == 90
    session.travel("history.undo", guard, False)
    assert lynx.bpm == 130.0


def test_undo_refuses_to_go_past_own_steps(lynx, session):
    lynx.user_edit()
    guard = session.read("status")["guard"]
    guard = session.write("tempo.set", {"bpm": 90}, guard)["guard"]
    guard = session.travel("history.undo", guard, False)["guard"]
    with pytest.raises(LynxError) as caught:
        session.travel("history.undo", guard, False)
    assert caught.value.code == "not_owner"
    assert lynx.bpm == 131.0
    session.travel("history.undo", guard, True)
    assert lynx.bpm == 130.0


def test_undo_refuses_a_user_step_made_after_ours(lynx, session):
    guard = session.read("status")["guard"]
    session.write("tempo.set", {"bpm": 90}, guard)
    lynx.user_edit()
    guard = session.read("status")["guard"]
    with pytest.raises(LynxError) as caught:
        session.travel("history.undo", guard, False)
    assert caught.value.code == "not_owner"
    assert lynx.bpm == 91


def test_write_without_effect_creates_no_own_step(lynx, session):
    guard = session.read("status")["guard"]
    guard = session.write("tempo.set", {"bpm": 130.0}, guard)["guard"]
    with pytest.raises(LynxError) as caught:
        session.travel("history.undo", guard, False)
    assert caught.value.code == "not_owner"


def test_stop_needs_no_guard(lynx, session):
    assert session.stop()["playing"] is False

import asyncio
import json

import pytest
from fake_lynx import TOKEN, full_note
from mcp import Client

from lynx_mcp.server import create_server


@pytest.fixture
def call(session):
    server = create_server(session)

    def run(name, **arguments):
        async def go():
            async with Client(server) as client:
                return await client.call_tool(name, arguments)

        result = asyncio.run(go())
        text = result.content[0].text
        assert TOKEN not in text
        return text if result.is_error else json.loads(text)

    return run


def tool_names(server):
    async def go():
        async with Client(server) as client:
            return {tool.name for tool in (await client.list_tools()).tools}

    return asyncio.run(go())


def test_read_only_mode_exposes_no_write_tool():
    names = tool_names(create_server(read_only=True))
    assert "status" in names and "pattern_notes" in names
    assert not names & {"tempo_set", "history_undo", "transport_play", "project_edit", "export_audio"}


def test_compact_notes_hide_defaults_but_keep_unknown_fields(call):
    first, second = call("pattern_notes", index=0)["notes"]
    assert first == {"note": 0, "start": 0, "length": 240, "channel": 0, "key": 60, "velocity": 0.78}
    assert second["slide"] is True and second["futureField"] == 3


def test_edit_notes_preserves_untouched_fields(call, lynx):
    guard = call("pattern_notes", index=0)["guard"]
    call(
        "pattern_edit_notes",
        guard=guard,
        index=0,
        update=[{"note": 1, "key": 67}],
        add=[{"start": 1920, "length": 480, "channel": 0, "key": 72}],
        remove=[0],
    )
    assert lynx.notes[0] == full_note(start=960, slide=True, futureField=3, key=67)
    added = full_note(start=1920, length=480, key=72, velocity=0.78)
    del added["repeat"]
    assert lynx.notes[1] == added


def test_edit_notes_reads_every_page(call, lynx):
    lynx.notes = [full_note(start=n) for n in range(600)]
    guard = call("status")["guard"]
    call("pattern_edit_notes", guard=guard, index=0, remove=[599])
    assert [note["start"] for note in lynx.notes] == list(range(599))


def test_edit_notes_with_stale_guard_writes_nothing(call, lynx):
    guard = call("status")["guard"]
    lynx.user_edit()
    assert "[changed]" in call("pattern_edit_notes", guard=guard, index=0, remove=[0])
    assert len(lynx.notes) == 2


def test_replace_notes_requires_every_field(call, lynx):
    guard = call("status")["guard"]
    incomplete = full_note()
    del incomplete["slide"]
    assert "slide" in call("pattern_replace_notes", guard=guard, index=0, new_notes=[incomplete])
    assert [request["op"] for request in lynx.requests] == ["status"]


def test_project_read_reassembles_pages_split_inside_a_character(call):
    root = call("project_read")
    assert root["outline"]["bpm"] == 130
    name = call("project_read", snapshot_id=root["snapshotId"], pointer="/patterns/0/name")
    assert name["summary"].startswith("text, 150000 characters")


def test_project_read_rejects_a_corrupted_document(call, lynx, monkeypatch):
    original = lynx._run

    def corrupted(op, args):
        page = original(op, args)
        page["documentHash"] = "0" * 64
        return page

    monkeypatch.setattr(lynx, "_run", corrupted)
    assert "does not match its hash" in call("project_read")


def test_uncertain_errors_are_labelled(call, lynx):
    guard = call("status")["guard"]
    lynx.drop_response = True
    assert "[uncertain]" in call("tempo_set", guard=guard, bpm=90)


def test_target_must_be_unambiguous(call):
    assert "[invalid]" in call("plugin_inspect", mixer_index=1)


def test_export_refuses_to_overwrite(call, tmp_path):
    project, output = tmp_path / "a.lynx", tmp_path / "a.wav"
    project.write_text("{}")
    output.write_text("already here")
    assert "already exists" in call("export_audio", project_path=str(project), output_path=str(output))
    assert output.read_text() == "already here"

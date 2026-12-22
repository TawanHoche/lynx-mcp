"""Outils MCP exposés à Claude."""

from __future__ import annotations

import functools
import json
import logging
import os
from collections.abc import Callable
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from lynx_mcp import __version__, document, notes, render
from lynx_mcp.errors import LynxError
from lynx_mcp.notes import FullNote, Index, Length, NewNote, NoteUpdate, Signed, Tick, Unit
from lynx_mcp.session import LynxSession

READ_ONLY_VARIABLE = "LYNX_MCP_READ_ONLY"

INSTRUCTIONS = """\
Controls the project open in LYNX SHARE (a digital audio workstation) through its local Remote Control API.

Method: read first (status, session_inspect…), then write, quoting the `guard` returned by that read. A guard
is only valid for the state that was read: if LYNX answers "changed", read again and revise the plan. Every
write returns a new guard that can be used for the next one; after a structural change (pattern, channel,
effect or clip added, moved or removed), read the indexes again too.
"uncertain" write: never resend it; read first to see whether it was applied.
Most writes require playback to be stopped (transport_stop). Each write is one undo step in LYNX.
Units: 960 ticks per quarter note; barTicks (status) = length of one bar; volumes, velocities and parameters
from 0 to 1; pan from -1 to 1; indexes start at 0. Mixer 0 = Master.
The API cannot save the project, change settings or add samples: ask the user to do it.
"""

Guard = Annotated[str, Field(description="Guard returned by the read this write was planned from")]
Offset = Annotated[int, Field(ge=0)]
Name = Annotated[str, Field(min_length=1, max_length=256)]
CatalogId = Annotated[str, Field(min_length=1, max_length=4096)]
Section = Literal["channels", "mixer", "patterns", "playlist"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ParameterChange(StrictModel):
    index: Index
    value: Unit
    expectedValue: Annotated[float, Field(ge=0, le=1, description="The value field read by plugin_inspect, unchanged")]


class PlaylistEdit(StrictModel):
    """add: kind + its source (pattern, channel or automation). Otherwise: clipId + the fields to change."""

    action: Literal["add", "update", "duplicate", "remove"]
    clipId: Annotated[str, Field(pattern=r"^[0-9a-fA-F]{16}$")] = ""
    kind: Literal["pattern", "audio", "automation"] = "pattern"
    pattern: Index = 0
    channel: Index = 0
    automation: Index = 0
    track: Index = 0
    start: Tick = 0
    length: Length = 1
    offset: Tick = 0
    offsetFraction: Annotated[float, Field(ge=-0.5, le=0.5)] = 0.0
    fadeIn: Tick = 0
    fadeOut: Tick = 0
    gain: Annotated[float, Field(ge=0, le=64)] = 1.0
    pan: Signed = 0.0
    pitch: Annotated[float, Field(ge=-12, le=12)] = 0.0
    stretch: Annotated[float, Field(ge=0.01, le=100)] = 1.0
    muted: bool = False
    reversed: bool = False


class PatchOperation(StrictModel):
    op: Literal["test", "add", "replace", "remove"]
    path: str
    value: Any = None


def _given(**values: Any) -> dict[str, Any]:
    """Arguments facultatifs : seuls ceux qui sont fournis partent vers LYNX."""
    return {name: value for name, value in values.items() if value is not None}


def _target(channel_index: int | None, mixer_index: int | None, effect_index: int | None) -> dict[str, Any]:
    if channel_index is not None and mixer_index is None and effect_index is None:
        return {"kind": "instrument", "channelIndex": channel_index}
    if channel_index is None and mixer_index is not None and effect_index is not None:
        return {"kind": "effect", "mixerIndex": mixer_index, "effectIndex": effect_index}
    raise LynxError(
        "Point to either an instrument (channel_index) or an effect (mixer_index and effect_index).", "invalid"
    )


def create_server(session: LynxSession | None = None, read_only: bool = False) -> MCPServer:
    lynx = session or LynxSession()
    server = MCPServer("lynx", instructions=INSTRUCTIONS, version=__version__, log_level="WARNING")
    snapshots: dict[str, document.Snapshot] = {}

    def register(function: Callable[..., dict[str, Any]], annotations: ToolAnnotations) -> None:
        @functools.wraps(function)
        def tool(**arguments: Any) -> str:
            try:
                result = function(**arguments)
            except LynxError as error:
                prefix = "uncertain" if error.uncertain else error.code
                raise ToolError(f"[{prefix}] {error}") from None
            return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

        tool.__annotations__ = {**function.__annotations__, "return": "str"}
        server.add_tool(tool, annotations=annotations, structured_output=False)

    def reader(function: Callable[..., dict[str, Any]]) -> None:
        register(function, ToolAnnotations(read_only_hint=True, open_world_hint=False))

    def writer(
        *, destructive: bool = False, idempotent: bool = False
    ) -> Callable[[Callable[..., dict[str, Any]]], None]:
        def decorate(function: Callable[..., dict[str, Any]]) -> None:
            if not read_only:
                register(
                    function,
                    ToolAnnotations(
                        read_only_hint=False,
                        destructive_hint=destructive,
                        idempotent_hint=idempotent,
                        open_world_hint=False,
                    ),
                )

        return decorate

    # --- Lecture -----------------------------------------------------------------------------------

    @reader
    def status() -> dict[str, Any]:
        """Summary of the open project: name, tempo, meter, transport, current pattern, counts."""
        return lynx.read("status")

    @reader
    def api_describe() -> dict[str, Any]:
        """Operations and capabilities of this LYNX's API (the reference if a tool is refused)."""
        return lynx.read("api.describe")

    @reader
    def session_inspect(
        sections: Annotated[
            list[Section] | None, Field(description="Wanted parts; all if omitted")
        ] = None,
    ) -> dict[str, Any]:
        """Overview: channels, mixer, patterns and playlist clips, with their indexes."""
        result = lynx.read("session.inspect")
        if sections is not None:
            for section in ("channels", "mixer", "patterns", "playlist"):
                if section not in sections:
                    result[section] = f"not requested ({len(result[section])} items)"
        return result

    @reader
    def changes(
        from_revision: Annotated[int, Field(ge=0)],
        limit: Annotated[int, Field(ge=1, le=128)] = 128,
    ) -> dict[str, Any]:
        """Changes observed since a revision. gap=true: incomplete history, read the project again."""
        return lynx.read("changes", {"fromRevision": from_revision, "limit": limit})

    @reader
    def device_state() -> dict[str, Any]:
        """Hash of the state of instruments and effects (playback must be stopped)."""
        return lynx.read("device.state")

    @reader
    def pattern_notes(
        index: Index,
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=256)] = 256,
        full: Annotated[bool, Field(description="true: every field, not rounded")] = False,
    ) -> dict[str, Any]:
        """Numbered notes of a pattern. Short view: a missing field has its default value (see defaults)."""
        result = lynx.read("pattern.notes", {"index": index, "offset": offset, "limit": limit})
        numbered = enumerate(result["notes"], start=result["offset"])
        if full:
            result["notes"] = [{"note": number, **note} for number, note in numbered]
        else:
            result["notes"] = [notes.compact(note, number) for number, note in numbered]
            result["defaults"] = {
                name: value for name, value in notes.DEFAULTS.items() if name not in notes.ALWAYS_SHOWN
            }
        return result

    @reader
    def playlist_inspect(
        offset: Offset = 0, limit: Annotated[int, Field(ge=1, le=1000)] = 250
    ) -> dict[str, Any]:
        """Detailed playlist: clips (clipId), tracks, arrangements and usable sources."""
        return lynx.read("playlist.inspect", {"offset": offset, "limit": limit})

    @reader
    def plugin_inspect(
        channel_index: Index | None = None,
        mixer_index: Index | None = None,
        effect_index: Index | None = None,
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=256)] = 128,
    ) -> dict[str, Any]:
        """Without a target: list of plugins and effects. With a target: parameters of a hosted instrument
        (channel_index) or of an effect (mixer_index + effect_index)."""
        args: dict[str, Any] = {"offset": offset, "limit": limit}
        if (channel_index, mixer_index, effect_index) != (None, None, None):
            args["target"] = _target(channel_index, mixer_index, effect_index)
        return lynx.read("plugin.inspect", args)

    @reader
    def instrument_catalog(
        query: Annotated[str, Field(max_length=256, description="Name or manufacturer")] = "",
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=512)] = 50,
    ) -> dict[str, Any]:
        """Instruments that can be loaded (copy instrumentId exactly)."""
        return lynx.read("instrument.catalog", {"query": query, "offset": offset, "limit": limit})

    @reader
    def effect_catalog(
        query: Annotated[str, Field(max_length=256, description="Name or manufacturer")] = "",
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=512)] = 50,
    ) -> dict[str, Any]:
        """Effects that can be loaded (copy effectId exactly)."""
        return lynx.read("effect.catalog", {"query": query, "offset": offset, "limit": limit})

    @reader
    def project_read(
        pointer: Annotated[str, Field(description="JSON pointer, e.g. /patterns/0/name; empty = root")] = "",
        snapshot_id: Annotated[
            str | None, Field(description="Snapshot already read; omitted = new read of the project")
        ] = None,
    ) -> dict[str, Any]:
        """Full native document (playback must be stopped): the value at the pointer, or an outline if long."""
        if snapshot_id is None:
            snapshot = lynx.exclusive(lambda: document.fetch(lynx))
            snapshots.clear()
            snapshots[snapshot.snapshot_id] = snapshot
        else:
            snapshot = _snapshot(snapshot_id)
        return {
            "guard": snapshot.guard,
            "snapshotId": snapshot.snapshot_id,
            "totalBytes": snapshot.total_bytes,
            **document.view(snapshot.document, pointer),
        }

    def _snapshot(snapshot_id: str) -> document.Snapshot:
        if snapshot_id not in snapshots:
            raise LynxError("Unknown or replaced snapshot: call project_read again without snapshot_id.", "changed")
        return snapshots[snapshot_id]

    # --- Écriture : tempo et patterns --------------------------------------------------------------

    @writer(idempotent=True)
    def tempo_set(guard: Guard, bpm: Annotated[float, Field(ge=10, le=522)]) -> dict[str, Any]:
        """Sets the project tempo."""
        return lynx.write("tempo.set", {"bpm": bpm}, guard)

    @writer()
    def pattern_create(
        guard: Guard,
        name: Name | None = None,
        index: Annotated[Index | None, Field(description="Insertion position; at the end if omitted")] = None,
        length_ticks: Annotated[
            Tick | None, Field(description="0 = automatic, otherwise a whole number of bars (n × barTicks)")
        ] = None,
    ) -> dict[str, Any]:
        """Creates an empty pattern and selects it."""
        return lynx.write("pattern.create", _given(name=name, index=index, lengthTicks=length_ticks), guard)

    @writer()
    def pattern_clone(guard: Guard, index: Index, name: Name | None = None) -> dict[str, Any]:
        """Duplicates a pattern right after the original."""
        return lynx.write("pattern.clone", _given(index=index, name=name), guard)

    @writer(idempotent=True)
    def pattern_set(
        guard: Guard,
        index: Index,
        name: Name | None = None,
        length_ticks: Annotated[
            Tick | None, Field(description="0 = automatic, otherwise a whole number of bars (n × barTicks)")
        ] = None,
    ) -> dict[str, Any]:
        """Renames a pattern or changes its length."""
        return lynx.write("pattern.set", _given(index=index, name=name, lengthTicks=length_ticks), guard)

    @writer(destructive=True)
    def pattern_edit_notes(
        guard: Guard,
        index: Index,
        add: list[NewNote] | None = None,
        update: list[NoteUpdate] | None = None,
        remove: Annotated[list[int] | None, Field(description="Numbers of the notes to remove")] = None,
    ) -> dict[str, Any]:
        """Adds, changes or removes notes and leaves everything else untouched. Prefer it to
        pattern_replace_notes. Note numbers come from pattern_notes and change after every write."""
        if not (add or update or remove):
            raise LynxError("Nothing to do: give add, update or remove.", "invalid")

        def edit() -> dict[str, Any]:
            expected = lynx.observation(guard)
            raw: list[dict[str, Any]] = []
            offset: int | None = 0
            while offset is not None:
                page = lynx.read("pattern.notes", {"index": index, "offset": offset, "limit": 256})
                if lynx.observation(page["guard"]) != expected:
                    raise LynxError("The project changed since that read: read the notes again.", "changed")
                raw += page["notes"]
                offset = page.get("nextOffset")
            edited = notes.retouch(raw, add or [], update or [], remove or [])
            return lynx.write("pattern.replace_notes", {"index": index, "notes": edited}, guard)

        return lynx.exclusive(edit)

    @writer(destructive=True)
    def pattern_replace_notes(guard: Guard, index: Index, new_notes: list[FullNote]) -> dict[str, Any]:
        """Replaces ALL the notes of a pattern. Each note must be complete: start from
        pattern_notes(full=true) so that no expression is lost."""
        wire = [notes.to_wire(note) for note in new_notes]
        return lynx.write("pattern.replace_notes", {"index": index, "notes": wire}, guard)

    # --- Écriture : instruments, effets, niveaux ---------------------------------------------------

    @writer()
    def channel_create(
        guard: Guard,
        instrument_id: CatalogId,
        name: Name | None = None,
        channel_index: Annotated[Index | None, Field(description="Position; at the end if omitted")] = None,
        mixer_index: Annotated[Index | None, Field(description="Destination mixer track")] = None,
    ) -> dict[str, Any]:
        """Adds a channel with an instrument from instrument_catalog."""
        args = _given(instrumentId=instrument_id, name=name, channelIndex=channel_index, mixerIndex=mixer_index)
        return lynx.write("channel.create", args, guard)

    @writer(destructive=True)
    def instrument_replace(
        guard: Guard, channel_index: Index, instrument_id: CatalogId, name: Name | None = None
    ) -> dict[str, Any]:
        """Replaces the instrument of a channel (its settings are lost unless undone). Without name, the
        channel takes the name of the new instrument."""
        args = _given(channelIndex=channel_index, instrumentId=instrument_id, name=name)
        return lynx.write("instrument.replace", args, guard)

    @writer()
    def effect_load(
        guard: Guard,
        mixer_index: Index,
        effect_id: CatalogId,
        effect_index: Annotated[Index | None, Field(description="Position; at the end if omitted")] = None,
    ) -> dict[str, Any]:
        """Loads an effect from effect_catalog on a mixer track."""
        args = _given(mixerIndex=mixer_index, effectId=effect_id, effectIndex=effect_index)
        return lynx.write("effect.load", args, guard)

    @writer(destructive=True)
    def effect_remove(guard: Guard, mixer_index: Index, effect_index: Index) -> dict[str, Any]:
        """Removes an effect from a mixer track."""
        return lynx.write("effect.remove", {"mixerIndex": mixer_index, "effectIndex": effect_index}, guard)

    @writer(idempotent=True)
    def plugin_parameters_set(
        guard: Guard,
        parameters: Annotated[list[ParameterChange], Field(min_length=1, max_length=64)],
        channel_index: Index | None = None,
        mixer_index: Index | None = None,
        effect_index: Index | None = None,
    ) -> dict[str, Any]:
        """Sets up to 64 parameters (0 to 1) of a hosted instrument or an effect, in one step."""
        args = {
            "target": _target(channel_index, mixer_index, effect_index),
            "parameters": [change.model_dump() for change in parameters],
        }
        return lynx.write("plugin.parameters_set", args, guard)

    @writer(idempotent=True)
    def channel_set(
        guard: Guard,
        index: Index,
        volume: Unit | None = None,
        pan: Signed | None = None,
        muted: bool | None = None,
    ) -> dict[str, Any]:
        """Volume, pan or mute of a channel."""
        return lynx.write("channel.set", _given(index=index, volume=volume, pan=pan, muted=muted), guard)

    @writer(idempotent=True)
    def mixer_set(
        guard: Guard,
        index: Index,
        volume: Unit | None = None,
        pan: Signed | None = None,
        muted: bool | None = None,
        solo: bool | None = None,
    ) -> dict[str, Any]:
        """Volume, pan, mute or solo of a mixer track."""
        args = _given(index=index, volume=volume, pan=pan, muted=muted, solo=solo)
        return lynx.write("mixer.set", args, guard)

    # --- Écriture : playlist, transport, historique, document --------------------------------------

    @writer(destructive=True)
    def playlist_edit(
        guard: Guard, edits: Annotated[list[PlaylistEdit], Field(min_length=1, max_length=128)]
    ) -> dict[str, Any]:
        """Adds, changes, duplicates or removes playlist clips, in one step."""
        wire = [edit.model_dump(exclude_unset=True) for edit in edits]
        return lynx.write("playlist.edit", {"edits": wire}, guard)

    @writer()
    def transport_play(guard: Guard) -> dict[str, Any]:
        """Starts playback in the current mode (Song or Pattern)."""
        return lynx.write("transport.play", {}, guard)

    @writer(idempotent=True)
    def transport_stop() -> dict[str, Any]:
        """Stops playback AND recording. Works without a guard."""
        return lynx.stop()

    @writer(destructive=True)
    def history_undo(guard: Guard, include_user_steps: bool = False) -> dict[str, Any]:
        """Undoes the last step if it came from this server. include_user_steps=true, only with the user's
        explicit approval: also undoes a step made by the user."""
        return lynx.travel("history.undo", guard, include_user_steps)

    @writer(destructive=True)
    def history_redo(guard: Guard, include_user_steps: bool = False) -> dict[str, Any]:
        """Redoes the step this server just undid (same rule as history_undo)."""
        return lynx.travel("history.redo", guard, include_user_steps)

    @writer(destructive=True)
    def project_edit(
        snapshot_id: Annotated[str, Field(description="Snapshot returned by project_read")],
        patch: Annotated[list[PatchOperation], Field(min_length=1, max_length=128)],
    ) -> dict[str, Any]:
        """Advanced: applies a JSON Patch to the native document, in one all-or-nothing step. Prefer the
        dedicated tools, which remap indexes. Start with test operations on the values that were read."""
        for operation in patch:
            if operation.op != "remove" and "value" not in operation.model_fields_set:
                raise LynxError(f"The {operation.op} operation on {operation.path} requires value.", "invalid")
        snapshot = _snapshot(snapshot_id)
        args = {
            "snapshotId": snapshot.snapshot_id,
            "expectedDocumentHash": snapshot.document_hash,
            "patch": [operation.model_dump(exclude_unset=True) for operation in patch],
        }
        return lynx.write("project.edit", args, snapshot.guard)

    # --- Hors ligne --------------------------------------------------------------------------------

    @writer()
    def export_audio(
        project_path: Annotated[str, Field(description="Saved .lynx project, absolute path")],
        output_path: Annotated[str, Field(description="Audio file to create, absolute path")],
    ) -> dict[str, Any]:
        """Renders a SAVED project to audio (wav, flac, ogg, mp3), without a window or the Remote API.
        Changes not saved in LYNX are not included. Never overwrites a file."""
        return render.export_audio(project_path, output_path)

    return server


def main() -> None:
    # La sortie standard est réservée au protocole MCP ; les journaux vont sur la sortie d'erreur.
    logging.getLogger("mcp").setLevel(logging.WARNING)
    read_only = os.environ.get(READ_ONLY_VARIABLE, "").strip().lower() in ("1", "true", "oui")
    create_server(read_only=read_only).run("stdio")

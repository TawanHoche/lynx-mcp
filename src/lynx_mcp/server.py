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
Pilote le projet ouvert dans LYNX SHARE (station audionumérique) par son API distante locale.

Méthode : lire (status, session_inspect…), puis écrire en citant le `guard` rendu par cette lecture. Un
guard ne vaut que pour l'état lu : si LYNX répond « changed », relire et revoir le plan. Chaque écriture
rend un nouveau guard, réutilisable pour la suivante ; après un changement de structure (pattern, canal,
effet ou clip ajouté, déplacé ou retiré), relire aussi les index.
Écriture « uncertain » : ne jamais la renvoyer ; relire d'abord pour voir si elle a été appliquée.
La plupart des écritures exigent la lecture arrêtée (transport_stop). Chaque écriture = une étape
d'annulation dans LYNX.
Unités : 960 ticks par noire ; barTicks (status) = longueur d'une mesure ; volumes, vélocités et paramètres
de 0 à 1 ; panoramique de -1 à 1 ; index à partir de 0. Mixer 0 = Master.
L'API ne sait ni enregistrer le projet, ni changer les réglages, ni ajouter de samples : le demander à
l'utilisateur.
"""

Guard = Annotated[str, Field(description="Repère rendu par la lecture qui a servi à préparer cette écriture")]
Offset = Annotated[int, Field(ge=0)]
Name = Annotated[str, Field(min_length=1, max_length=256)]
CatalogId = Annotated[str, Field(min_length=1, max_length=4096)]
Section = Literal["channels", "mixer", "patterns", "playlist"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ParameterChange(StrictModel):
    index: Index
    value: Unit
    expectedValue: Annotated[float, Field(ge=0, le=1, description="Champ value lu par plugin_inspect, tel quel")]


class PlaylistEdit(StrictModel):
    """add : kind + source (pattern, channel ou automation). Sinon : clipId + champs à changer."""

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
        "Désigner soit un instrument (channel_index), soit un effet (mixer_index et effect_index).", "invalid"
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
        """Résumé du projet ouvert : nom, tempo, mesure, transport, pattern courant, compteurs."""
        return lynx.read("status")

    @reader
    def api_describe() -> dict[str, Any]:
        """Opérations et capacités de l'API de ce LYNX (référence si un outil est refusé)."""
        return lynx.read("api.describe")

    @reader
    def session_inspect(
        sections: Annotated[
            list[Section] | None, Field(description="Parties voulues ; toutes si omis")
        ] = None,
    ) -> dict[str, Any]:
        """Vue d'ensemble : canaux, mixer, patterns et clips de playlist, avec leurs index."""
        result = lynx.read("session.inspect")
        if sections is not None:
            for section in ("channels", "mixer", "patterns", "playlist"):
                if section not in sections:
                    result[section] = f"non demandé ({len(result[section])} éléments)"
        return result

    @reader
    def changes(
        from_revision: Annotated[int, Field(ge=0)],
        limit: Annotated[int, Field(ge=1, le=128)] = 128,
    ) -> dict[str, Any]:
        """Changements observés depuis une révision. gap=true : historique incomplet, relire le projet."""
        return lynx.read("changes", {"fromRevision": from_revision, "limit": limit})

    @reader
    def device_state() -> dict[str, Any]:
        """Empreinte de l'état des instruments et effets (lecture arrêtée)."""
        return lynx.read("device.state")

    @reader
    def pattern_notes(
        index: Index,
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=256)] = 256,
        full: Annotated[bool, Field(description="true : tous les champs, sans arrondi")] = False,
    ) -> dict[str, Any]:
        """Notes d'un pattern, numérotées. Vue courte : un champ absent a sa valeur par défaut (defaults)."""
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
        """Playlist détaillée : clips (clipId), pistes, arrangements et sources utilisables."""
        return lynx.read("playlist.inspect", {"offset": offset, "limit": limit})

    @reader
    def plugin_inspect(
        channel_index: Index | None = None,
        mixer_index: Index | None = None,
        effect_index: Index | None = None,
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=256)] = 128,
    ) -> dict[str, Any]:
        """Sans cible : liste des plugins et effets. Avec cible : paramètres d'un instrument hébergé
        (channel_index) ou d'un effet (mixer_index + effect_index)."""
        args: dict[str, Any] = {"offset": offset, "limit": limit}
        if (channel_index, mixer_index, effect_index) != (None, None, None):
            args["target"] = _target(channel_index, mixer_index, effect_index)
        return lynx.read("plugin.inspect", args)

    @reader
    def instrument_catalog(
        query: Annotated[str, Field(max_length=256, description="Nom ou éditeur")] = "",
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=512)] = 50,
    ) -> dict[str, Any]:
        """Instruments chargeables (instrumentId à recopier exactement)."""
        return lynx.read("instrument.catalog", {"query": query, "offset": offset, "limit": limit})

    @reader
    def effect_catalog(
        query: Annotated[str, Field(max_length=256, description="Nom ou éditeur")] = "",
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=512)] = 50,
    ) -> dict[str, Any]:
        """Effets chargeables (effectId à recopier exactement)."""
        return lynx.read("effect.catalog", {"query": query, "offset": offset, "limit": limit})

    @reader
    def project_read(
        pointer: Annotated[str, Field(description="Pointeur JSON, ex. /patterns/0/name ; vide = racine")] = "",
        snapshot_id: Annotated[
            str | None, Field(description="Instantané déjà lu ; omis = nouvelle lecture du projet")
        ] = None,
    ) -> dict[str, Any]:
        """Document natif complet (lecture arrêtée) : rend la valeur au pointeur, ou un plan si c'est long."""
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
            raise LynxError("Instantané inconnu ou remplacé : relancer project_read sans snapshot_id.", "changed")
        return snapshots[snapshot_id]

    # --- Écriture : tempo et patterns --------------------------------------------------------------

    @writer(idempotent=True)
    def tempo_set(guard: Guard, bpm: Annotated[float, Field(ge=10, le=522)]) -> dict[str, Any]:
        """Change le tempo du projet."""
        return lynx.write("tempo.set", {"bpm": bpm}, guard)

    @writer()
    def pattern_create(
        guard: Guard,
        name: Name | None = None,
        index: Annotated[Index | None, Field(description="Position d'insertion ; à la fin si omis")] = None,
        length_ticks: Annotated[
            Tick | None, Field(description="0 = automatique, sinon un nombre entier de mesures (n × barTicks)")
        ] = None,
    ) -> dict[str, Any]:
        """Crée un pattern vide et le sélectionne."""
        return lynx.write("pattern.create", _given(name=name, index=index, lengthTicks=length_ticks), guard)

    @writer()
    def pattern_clone(guard: Guard, index: Index, name: Name | None = None) -> dict[str, Any]:
        """Duplique un pattern juste après l'original."""
        return lynx.write("pattern.clone", _given(index=index, name=name), guard)

    @writer(idempotent=True)
    def pattern_set(
        guard: Guard,
        index: Index,
        name: Name | None = None,
        length_ticks: Annotated[
            Tick | None, Field(description="0 = automatique, sinon un nombre entier de mesures (n × barTicks)")
        ] = None,
    ) -> dict[str, Any]:
        """Renomme un pattern ou change sa longueur."""
        return lynx.write("pattern.set", _given(index=index, name=name, lengthTicks=length_ticks), guard)

    @writer(destructive=True)
    def pattern_edit_notes(
        guard: Guard,
        index: Index,
        add: list[NewNote] | None = None,
        update: list[NoteUpdate] | None = None,
        remove: Annotated[list[int] | None, Field(description="Numéros des notes à retirer")] = None,
    ) -> dict[str, Any]:
        """Ajoute, retouche ou retire des notes en gardant tout le reste intact. À préférer à
        pattern_replace_notes. Les numéros viennent de pattern_notes et changent après chaque écriture."""
        if not (add or update or remove):
            raise LynxError("Rien à faire : fournir add, update ou remove.", "invalid")

        def edit() -> dict[str, Any]:
            expected = lynx.observation(guard)
            raw: list[dict[str, Any]] = []
            offset: int | None = 0
            while offset is not None:
                page = lynx.read("pattern.notes", {"index": index, "offset": offset, "limit": 256})
                if lynx.observation(page["guard"]) != expected:
                    raise LynxError("Le projet a changé depuis cette lecture : relire les notes.", "changed")
                raw += page["notes"]
                offset = page.get("nextOffset")
            edited = notes.retouch(raw, add or [], update or [], remove or [])
            return lynx.write("pattern.replace_notes", {"index": index, "notes": edited}, guard)

        return lynx.exclusive(edit)

    @writer(destructive=True)
    def pattern_replace_notes(guard: Guard, index: Index, new_notes: list[FullNote]) -> dict[str, Any]:
        """Remplace TOUTES les notes d'un pattern. Chaque note doit être complète : partir de
        pattern_notes(full=true) pour ne pas perdre d'expression."""
        wire = [notes.to_wire(note) for note in new_notes]
        return lynx.write("pattern.replace_notes", {"index": index, "notes": wire}, guard)

    # --- Écriture : instruments, effets, niveaux ---------------------------------------------------

    @writer()
    def channel_create(
        guard: Guard,
        instrument_id: CatalogId,
        name: Name | None = None,
        channel_index: Annotated[Index | None, Field(description="Position ; à la fin si omis")] = None,
        mixer_index: Annotated[Index | None, Field(description="Piste de mixer de destination")] = None,
    ) -> dict[str, Any]:
        """Ajoute un canal avec un instrument de instrument_catalog."""
        args = _given(instrumentId=instrument_id, name=name, channelIndex=channel_index, mixerIndex=mixer_index)
        return lynx.write("channel.create", args, guard)

    @writer(destructive=True)
    def instrument_replace(
        guard: Guard, channel_index: Index, instrument_id: CatalogId, name: Name | None = None
    ) -> dict[str, Any]:
        """Remplace l'instrument d'un canal (ses réglages sont perdus, sauf annulation). Sans name, le canal
        prend le nom du nouvel instrument."""
        args = _given(channelIndex=channel_index, instrumentId=instrument_id, name=name)
        return lynx.write("instrument.replace", args, guard)

    @writer()
    def effect_load(
        guard: Guard,
        mixer_index: Index,
        effect_id: CatalogId,
        effect_index: Annotated[Index | None, Field(description="Position ; à la fin si omis")] = None,
    ) -> dict[str, Any]:
        """Charge un effet de effect_catalog sur une piste de mixer."""
        args = _given(mixerIndex=mixer_index, effectId=effect_id, effectIndex=effect_index)
        return lynx.write("effect.load", args, guard)

    @writer(destructive=True)
    def effect_remove(guard: Guard, mixer_index: Index, effect_index: Index) -> dict[str, Any]:
        """Retire un effet d'une piste de mixer."""
        return lynx.write("effect.remove", {"mixerIndex": mixer_index, "effectIndex": effect_index}, guard)

    @writer(idempotent=True)
    def plugin_parameters_set(
        guard: Guard,
        parameters: Annotated[list[ParameterChange], Field(min_length=1, max_length=64)],
        channel_index: Index | None = None,
        mixer_index: Index | None = None,
        effect_index: Index | None = None,
    ) -> dict[str, Any]:
        """Règle jusqu'à 64 paramètres (0 à 1) d'un instrument hébergé ou d'un effet, en une étape."""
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
        """Volume, panoramique ou muet d'un canal."""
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
        """Volume, panoramique, muet ou solo d'une piste de mixer."""
        args = _given(index=index, volume=volume, pan=pan, muted=muted, solo=solo)
        return lynx.write("mixer.set", args, guard)

    # --- Écriture : playlist, transport, historique, document --------------------------------------

    @writer(destructive=True)
    def playlist_edit(
        guard: Guard, edits: Annotated[list[PlaylistEdit], Field(min_length=1, max_length=128)]
    ) -> dict[str, Any]:
        """Ajoute, modifie, duplique ou retire des clips de la playlist, en une étape."""
        wire = [edit.model_dump(exclude_unset=True) for edit in edits]
        return lynx.write("playlist.edit", {"edits": wire}, guard)

    @writer()
    def transport_play(guard: Guard) -> dict[str, Any]:
        """Lance la lecture dans le mode courant (Song ou Pattern)."""
        return lynx.write("transport.play", {}, guard)

    @writer(idempotent=True)
    def transport_stop() -> dict[str, Any]:
        """Arrête la lecture ET l'enregistrement. Fonctionne sans repère."""
        return lynx.stop()

    @writer(destructive=True)
    def history_undo(guard: Guard, include_user_steps: bool = False) -> dict[str, Any]:
        """Annule la dernière étape si elle vient de ce serveur. include_user_steps=true, seulement avec
        l'accord explicite de l'utilisateur : annule aussi une étape faite par lui."""
        return lynx.travel("history.undo", guard, include_user_steps)

    @writer(destructive=True)
    def history_redo(guard: Guard, include_user_steps: bool = False) -> dict[str, Any]:
        """Rétablit l'étape que ce serveur vient d'annuler (même règle que history_undo)."""
        return lynx.travel("history.redo", guard, include_user_steps)

    @writer(destructive=True)
    def project_edit(
        snapshot_id: Annotated[str, Field(description="Instantané rendu par project_read")],
        patch: Annotated[list[PatchOperation], Field(min_length=1, max_length=128)],
    ) -> dict[str, Any]:
        """Avancé : applique un JSON Patch au document natif, en une étape tout ou rien. Préférer les outils
        dédiés, qui recalculent les index. Commencer par des opérations test sur les valeurs lues."""
        for operation in patch:
            if operation.op != "remove" and "value" not in operation.model_fields_set:
                raise LynxError(f"L'opération {operation.op} sur {operation.path} exige value.", "invalid")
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
        project_path: Annotated[str, Field(description="Projet .lynx enregistré, chemin absolu")],
        output_path: Annotated[str, Field(description="Fichier audio à créer, chemin absolu")],
    ) -> dict[str, Any]:
        """Rend un projet ENREGISTRÉ en audio (wav, flac, ogg, mp3), sans fenêtre et sans l'API distante.
        Les modifications non enregistrées dans LYNX n'y sont pas. N'écrase jamais un fichier."""
        return render.export_audio(project_path, output_path)

    return server


def main() -> None:
    # La sortie standard est réservée au protocole MCP ; les journaux vont sur la sortie d'erreur.
    logging.getLogger("mcp").setLevel(logging.WARNING)
    read_only = os.environ.get(READ_ONLY_VARIABLE, "").strip().lower() in ("1", "true", "oui")
    create_server(read_only=read_only).run("stdio")

"""Notes de pattern : schémas d'entrée, vue allégée et retouches ciblées.

`pattern.replace_notes` remplace toutes les notes et exige chaque champ. Pour ne perdre aucune expression,
les retouches partent toujours des notes brutes relues dans LYNX ; la vue allégée ne sert qu'à l'affichage.
"""

from __future__ import annotations

import math
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field

from lynx_mcp.errors import LynxError

MAX_NOTES = 10000

# Valeurs par défaut d'une note dans LYNX 0.1.34.
DEFAULTS: dict[str, Any] = {
    "velocity": 0.78,
    "pan": 0.0,
    "muted": False,
    "finePitch": 0.0,
    "slide": False,
    "porta": False,
    "release": 0.5,
    "modX": 0.5,
    "modY": 0.5,
    "colour": 0,
    "group": 0,
    "chance": 1.0,
    "velocityRange": 0.0,
    "chanceGroup": 0,
    "chanceOne": False,
    "expression": {"pitch": [], "timbre": [], "pressure": []},
    "repeat": 0,
}
ALWAYS_SHOWN = ("start", "length", "channel", "key", "velocity")

Tick = Annotated[int, Field(ge=0, le=1_000_000_000)]
Length = Annotated[int, Field(ge=1, le=1_000_000_000)]
Unit = Annotated[float, Field(ge=0, le=1)]
Signed = Annotated[float, Field(ge=-1, le=1)]
Index = Annotated[int, Field(ge=0)]
Point = Annotated[list[float], Field(min_length=2, max_length=2)]


class Expression(BaseModel):
    """Courbes MPE : listes de points [tick, valeur], ticks croissants depuis le début de la note."""

    model_config = ConfigDict(extra="forbid")

    pitch: list[Point]
    timbre: list[Point]
    pressure: list[Point]


class _OptionalNoteFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repeat: Annotated[int, Field(ge=0, le=14)] = 0
    ratchets: Annotated[int, Field(ge=0, le=8)] = 0
    ratchetVelocity: Signed = 0.0
    condition: Index = 0
    cycle: Annotated[int, Field(ge=0, le=16)] = 0
    cycleMask: Annotated[int, Field(ge=0, le=65535)] = 0


class FullNote(_OptionalNoteFields):
    """Note complète : tous les champs exigés par LYNX sont obligatoires."""

    start: Tick
    length: Length
    channel: Index
    key: Annotated[int, Field(ge=0, le=127)]
    velocity: Unit
    pan: Signed
    muted: bool
    finePitch: Annotated[float, Field(ge=-120, le=120)]
    slide: bool
    porta: bool
    release: Unit
    modX: Unit
    modY: Unit
    colour: Annotated[int, Field(ge=0, le=15)]
    group: Index
    chance: Unit
    velocityRange: Signed
    chanceGroup: Index
    chanceOne: bool
    expression: Expression


class NewNote(_OptionalNoteFields):
    """Note à ajouter : seuls start, length, channel et key sont obligatoires."""

    start: Tick
    length: Length
    channel: Index
    key: Annotated[int, Field(ge=0, le=127, description="Note MIDI, 60 = do central")]
    velocity: Unit = DEFAULTS["velocity"]
    pan: Signed = 0.0
    muted: bool = False
    finePitch: Annotated[float, Field(ge=-120, le=120)] = 0.0
    slide: bool = False
    porta: bool = False
    release: Unit = 0.5
    modX: Unit = 0.5
    modY: Unit = 0.5
    colour: Annotated[int, Field(ge=0, le=15)] = 0
    group: Index = 0
    chance: Unit = 1.0
    velocityRange: Signed = 0.0
    chanceGroup: Index = 0
    chanceOne: bool = False
    expression: Expression = Field(default_factory=lambda: Expression(pitch=[], timbre=[], pressure=[]))


class NoteUpdate(_OptionalNoteFields):
    """Retouche d'une note existante : seuls les champs fournis changent."""

    note: Annotated[int, Field(ge=0, description="Numéro de la note dans pattern_notes")]
    start: Tick = 0
    length: Length = 1
    channel: Index = 0
    key: Annotated[int, Field(ge=0, le=127)] = 0
    velocity: Unit = 0.0
    pan: Signed = 0.0
    muted: bool = False
    finePitch: Annotated[float, Field(ge=-120, le=120)] = 0.0
    slide: bool = False
    porta: bool = False
    release: Unit = 0.0
    modX: Unit = 0.0
    modY: Unit = 0.0
    colour: Annotated[int, Field(ge=0, le=15)] = 0
    group: Index = 0
    chance: Unit = 0.0
    velocityRange: Signed = 0.0
    chanceGroup: Index = 0
    chanceOne: bool = False
    expression: Expression | None = None


def to_wire(note: FullNote | NewNote) -> dict[str, Any]:
    """Champs obligatoires toujours présents ; les facultatifs de LYNX seulement s'ils sont fournis."""
    optional = set(_OptionalNoteFields.model_fields)
    given = note.model_fields_set
    return {name: value for name, value in note.model_dump().items() if name not in optional or name in given}


def compact(note: dict[str, Any], number: int) -> dict[str, Any]:
    """Vue courte : champs à leur valeur par défaut masqués, champs inconnus toujours montrés."""
    shown: dict[str, Any] = {"note": number}
    for name, value in note.items():
        if name in ALWAYS_SHOWN or name not in DEFAULTS or not _same(value, DEFAULTS[name]):
            shown[name] = round(value, 6) if isinstance(value, float) else value
    return shown


def retouch(
    notes: list[dict[str, Any]], add: list[NewNote], update: list[NoteUpdate], remove: list[int]
) -> list[dict[str, Any]]:
    """Applique des retouches à des notes brutes sans altérer les champs non cités."""
    touched = [change.note for change in update] + remove
    if len(set(touched)) != len(touched):
        raise LynxError("Une même note est citée deux fois dans update/remove.", "invalid")
    if unknown := [number for number in touched if not 0 <= number < len(notes)]:
        raise LynxError(f"Notes inexistantes dans ce pattern : {unknown}.", "invalid")

    changes = {change.note: change.model_dump(exclude_unset=True, exclude={"note"}) for change in update}
    if empty := [number for number, fields in changes.items() if not fields]:
        raise LynxError(f"Aucun champ à modifier pour les notes {empty}.", "invalid")
    if any(fields.get("expression", ...) is None for fields in changes.values()):
        raise LynxError("expression ne peut pas être null ; des listes vides l'effacent.", "invalid")

    dropped = set(remove)
    result = [{**note, **changes.get(n, {})} for n, note in enumerate(notes) if n not in dropped]
    result += [to_wire(note) for note in add]
    if len(result) > MAX_NOTES:
        raise LynxError(f"LYNX accepte au plus {MAX_NOTES} notes par pattern.", "limit")
    return result


def _same(value: Any, default: Any) -> bool:
    if isinstance(default, float) and isinstance(value, (int, float)):
        return math.isclose(value, default, abs_tol=1e-6)
    return value == default

"""Garde-fous d'édition : repères de lecture, écritures incertaines et propriété des étapes d'annulation.

LYNX exige que chaque écriture cite l'identité du projet, l'époque du contrôle et la révision observées en
la préparant. La session condense ce triplet dans un « repère » court, rendu par chaque lecture et exigé
par chaque écriture : une modification ne peut donc viser qu'un état du projet réellement lu.
"""

from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from lynx_mcp.client import LynxClient
from lynx_mcp.errors import LynxError

MAX_GUARDS = 64
HISTORY_OPERATIONS = ("history.undo", "history.redo")


@dataclass(frozen=True)
class Observation:
    """Le triplet d'identité que LYNX joint à toute réponse réussie."""

    project_id: str
    epoch: str
    revision: int

    @classmethod
    def of(cls, result: dict[str, Any]) -> Observation:
        project_id, epoch, revision = (
            result.get("projectId"),
            result.get("controlEpoch"),
            result.get("revision"),
        )
        if not isinstance(project_id, str) or not isinstance(epoch, str) or type(revision) is not int:
            raise LynxError("Réponse de LYNX sans identité de projet.", "failed")
        return cls(project_id, epoch, revision)

    @property
    def guard(self) -> str:
        digest = hashlib.sha256(f"{self.project_id}\n{self.epoch}".encode()).hexdigest()
        return f"r{self.revision}-{digest[:10]}"

    @property
    def expectations(self) -> dict[str, Any]:
        return {
            "expectedProjectId": self.project_id,
            "expectedEpoch": self.epoch,
            "expectedRevision": self.revision,
        }


class LynxSession:
    def __init__(self, client: LynxClient | None = None) -> None:
        self._client = client or LynxClient()
        # Le SDK exécute les outils dans des fils séparés ; LYNX traite une connexion à la fois.
        self._lock = threading.RLock()
        self._guards: OrderedDict[str, Observation] = OrderedDict()
        # État du projet laissé par notre dernière modification, et nombre d'étapes qui sont à nous de
        # part et d'autre. Dès que quelqu'un d'autre modifie le projet, le sommet de l'historique n'est
        # plus à nous.
        self._own_tip: Observation | None = None
        self._own_undo = 0
        self._own_redo = 0

    def read(self, operation: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            return self._publish(self._client.call(operation, args))

    def write(self, operation: str, args: dict[str, Any], guard: str) -> dict[str, Any]:
        """Envoie une écriture unique, liée à l'observation que désigne `guard`."""
        with self._lock:
            before = self.observation(guard)
            result = self._send(operation, {**args, **before.expectations})
            after = Observation.of(result)
            if after != before:
                self._record_step(before, after)
            return self._publish(result)

    def stop(self) -> dict[str, Any]:
        """Arrêt d'urgence : LYNX l'accepte même avec un repère périmé."""
        with self._lock:
            return self._publish(self._send("transport.stop", {}))

    def travel(self, operation: str, guard: str, include_user_steps: bool) -> dict[str, Any]:
        """Annule ou rétablit une étape, en refusant par défaut de toucher à celles de l'utilisateur."""
        if operation not in HISTORY_OPERATIONS:
            raise ValueError(operation)
        undo = operation == "history.undo"
        with self._lock:
            before = self.observation(guard)
            available = self._own_undo if undo else self._own_redo
            own = before == self._own_tip and available > 0
            if not own and not include_user_steps:
                raise LynxError(
                    "La prochaine étape de l'historique n'a pas été créée par ce serveur : elle appartient "
                    "peut-être à l'utilisateur. Lui demander son accord, puis relancer avec "
                    "include_user_steps=true.",
                    "not_owner",
                )
            result = self._send(operation, before.expectations)
            after = Observation.of(result)
            if own and after != before:
                shift = 1 if undo else -1
                self._own_undo -= shift
                self._own_redo += shift
                self._own_tip = after
            elif after != before:
                self._forget_steps()
            return self._publish(result)

    def exclusive(self, work: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Enchaîne plusieurs appels sans qu'un autre outil du serveur s'intercale."""
        with self._lock:
            return work()

    def observation(self, guard: str) -> Observation:
        known = self._guards.get(guard)
        if known is None:
            raise LynxError(
                "Repère inconnu ou périmé : relire le projet (status, session_inspect…) et préparer "
                "l'écriture à partir de cette lecture.",
                "changed",
            )
        return known

    def _send(self, operation: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._client.call(operation, args)
        except LynxError as error:
            if error.uncertain:
                # On ne sait plus où en est le projet : toute écriture suivante exigera une relecture.
                self._guards.clear()
                self._forget_steps()
            elif error.code == "changed":
                self._guards.clear()
            raise

    def _publish(self, result: dict[str, Any]) -> dict[str, Any]:
        """Remplace le triplet brut par le repère à citer dans la prochaine écriture."""
        seen = Observation.of(result)
        self._guards[seen.guard] = seen
        self._guards.move_to_end(seen.guard)
        while len(self._guards) > MAX_GUARDS:
            self._guards.popitem(last=False)
        rest = {key: value for key, value in result.items() if key not in ("projectId", "controlEpoch")}
        return {"guard": seen.guard, **rest}

    def _record_step(self, before: Observation, after: Observation) -> None:
        self._own_undo = self._own_undo + 1 if before == self._own_tip else 1
        self._own_redo = 0
        self._own_tip = after

    def _forget_steps(self) -> None:
        self._own_tip = None
        self._own_undo = self._own_redo = 0

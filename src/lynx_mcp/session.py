"""Editing safeguards: read guards, uncertain writes and ownership of undo steps.

LYNX requires every write to quote the project identity, control epoch and revision observed while planning it.
The session condenses that triple into a short "guard", returned by every read and required by every write: a
change can therefore only target a project state that was actually read.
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
    """The identity triple LYNX attaches to every successful response."""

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
            raise LynxError("Response from LYNX without a project identity.", "failed")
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
        # The SDK runs tools in separate threads; LYNX handles one connection at a time.
        self._lock = threading.RLock()
        self._guards: OrderedDict[str, Observation] = OrderedDict()
        # Project state left by our last change, and how many steps on either side of it are ours. As soon
        # as someone else edits the project, the top of the history is no longer ours.
        self._own_tip: Observation | None = None
        self._own_undo = 0
        self._own_redo = 0

    def read(self, operation: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            return self._publish(self._client.call(operation, args))

    def write(self, operation: str, args: dict[str, Any], guard: str) -> dict[str, Any]:
        """Sends a single write, bound to the observation `guard` refers to."""
        with self._lock:
            before = self.observation(guard)
            result = self._send(operation, {**args, **before.expectations})
            after = Observation.of(result)
            if after != before:
                self._record_step(before, after)
            return self._publish(result)

    def stop(self) -> dict[str, Any]:
        """Emergency stop: LYNX accepts it even with an expired guard."""
        with self._lock:
            return self._publish(self._send("transport.stop", {}))

    def travel(self, operation: str, guard: str, include_user_steps: bool) -> dict[str, Any]:
        """Undoes or redoes one step, refusing by default to touch the user's own."""
        if operation not in HISTORY_OPERATIONS:
            raise ValueError(operation)
        undo = operation == "history.undo"
        with self._lock:
            before = self.observation(guard)
            available = self._own_undo if undo else self._own_redo
            own = before == self._own_tip and available > 0
            if not own and not include_user_steps:
                raise LynxError(
                    "The next history step was not created by this server: it may belong to the user. Ask for "
                    "their approval, then call again with include_user_steps=true.",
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
        """Chains several calls without another tool of this server getting in between."""
        with self._lock:
            return work()

    def observation(self, guard: str) -> Observation:
        known = self._guards.get(guard)
        if known is None:
            raise LynxError(
                "Unknown or expired guard: read the project again (status, session_inspect…) and plan the "
                "write from that read.",
                "changed",
            )
        return known

    def _send(self, operation: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            return self._client.call(operation, args)
        except LynxError as error:
            if error.uncertain:
                # The project state is no longer known: any further write will require a new read.
                self._guards.clear()
                self._forget_steps()
            elif error.code == "changed":
                self._guards.clear()
            raise

    def _publish(self, result: dict[str, Any]) -> dict[str, Any]:
        """Replaces the raw triple with the guard to quote in the next write."""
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

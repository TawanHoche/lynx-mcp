"""Faux LYNX minimal : vraie poignée de main lynx-control/1, projet en mémoire, pannes à la demande."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socket
import threading
from typing import Any

from lynx_mcp.discovery import Discovery

TOKEN = "0123456789abcdef" * 4
PROTOCOL = "lynx-control/1"


def full_note(**changes: Any) -> dict[str, Any]:
    note = {
        "start": 0, "length": 240, "channel": 0, "key": 60, "velocity": 0.7799999713897705, "pan": 0.0,
        "muted": False, "finePitch": 0.0, "slide": False, "porta": False, "release": 0.5, "modX": 0.5,
        "modY": 0.5, "colour": 0, "group": 0, "chance": 1.0, "velocityRange": 0.0, "chanceGroup": 0,
        "chanceOne": False, "expression": {"pitch": [], "timbre": [], "pressure": []}, "repeat": 0,
    }
    return {**note, **changes}


class FakeLynx:
    def __init__(self) -> None:
        self.bpm = 130.0
        self.revision = 7
        self.epoch = "e" * 64
        self.project_id = "projet-de-test"
        self.notes = [full_note(), full_note(start=960, slide=True, futureField=3)]
        self.document = json.dumps({"bpm": 130, "patterns": [{"name": "Élan " * 30000}]}, ensure_ascii=False).encode()
        self.undo: list[tuple[float, list[dict[str, Any]]]] = []
        self.redo: list[tuple[float, list[dict[str, Any]]]] = []
        self.requests: list[dict[str, Any]] = []
        self.frames: list[dict[str, Any]] = []
        self.wrong_proof = False
        self.drop_response = False
        self.forced_error: dict[str, Any] | None = None
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def discovery(self) -> Discovery:
        return Discovery(self._listener.getsockname()[1], 1234, "0.1.34", TOKEN)

    def close(self) -> None:
        self._listener.close()

    def user_edit(self) -> None:
        self.undo.append((self.bpm, self.notes))
        self.bpm += 1
        self.revision += 1

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._listener.accept()
            except OSError:
                return
            with connection, connection.makefile("rwb") as stream:
                try:
                    self._connection(stream)
                except (OSError, ValueError):
                    pass

    def _connection(self, stream: Any) -> None:
        def send(value: dict[str, Any]) -> None:
            stream.write(json.dumps(value, ensure_ascii=False).encode() + b"\n")
            stream.flush()

        def receive() -> dict[str, Any]:
            frame = json.loads(stream.readline())
            self.frames.append(frame)
            return frame

        def proof(role: str, client: str, server: str) -> str:
            message = f"{PROTOCOL}\n{role}\n{client}\n{server}".encode()
            return hmac.new(TOKEN.encode(), message, hashlib.sha256).hexdigest()

        hello = receive()
        nonce = "a" * 32
        server_proof = "0" * 64 if self.wrong_proof else proof("server", hello["nonce"], nonce)
        send({"type": "challenge", "protocol": PROTOCOL, "nonce": nonce, "proof": server_proof})
        if receive().get("proof") != proof("client", hello["nonce"], nonce):
            return
        send({"type": "ready", "protocol": PROTOCOL})
        request = receive()
        self.requests.append(request)
        response = self.forced_error or self._dispatch(request["op"], request["args"])
        if not self.drop_response:
            send(response)

    def _dispatch(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        reads = {"status", "pattern.notes", "project.read", "transport.stop"}
        if op not in reads and (
            args.get("expectedProjectId"), args.get("expectedEpoch"), args.get("expectedRevision")
        ) != (self.project_id, self.epoch, self.revision):
            return {"ok": False, "error": "Project changed", "code": "changed", "uncertain": False}
        result = self._run(op, args)
        identity = {"projectId": self.project_id, "controlEpoch": self.epoch, "revision": self.revision}
        return {"ok": True, "result": {**result, **identity}}

    def _run(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        if op == "status":
            return {"bpm": self.bpm}
        if op == "transport.stop":
            return {"playing": False}
        if op == "pattern.notes":
            offset, limit = args["offset"], args["limit"]
            page = {"index": args["index"], "offset": offset, "totalNotes": len(self.notes)}
            page["notes"] = self.notes[offset : offset + limit]
            if offset + limit < len(self.notes):
                page["nextOffset"] = offset + limit
            return page
        if op == "project.read":
            offset, limit = args.get("offset", 0), args["limit"]
            page = {
                "snapshotId": "5" * 32, "documentHash": hashlib.sha256(self.document).hexdigest(),
                "encoding": "base64", "data": base64.b64encode(self.document[offset : offset + limit]).decode(),
                "offset": offset, "totalBytes": len(self.document),
            }
            if offset + limit < len(self.document):
                page["nextOffset"] = offset + limit
            return page
        if op in ("history.undo", "history.redo"):
            source, target = (self.undo, self.redo) if op == "history.undo" else (self.redo, self.undo)
            if source:
                target.append((self.bpm, self.notes))
                self.bpm, self.notes = source.pop()
                self.revision += 1
            return {"changed": True}
        before = (self.bpm, self.notes)
        if op == "tempo.set":
            self.bpm = args["bpm"]
        elif op == "pattern.replace_notes":
            self.notes = args["notes"]
        if (self.bpm, self.notes) != before:
            self.undo.append(before)
            self.redo.clear()
            self.revision += 1
        return {"bpm": self.bpm}

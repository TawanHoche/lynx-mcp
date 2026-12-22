"""Client du protocole lynx-control/1, écrit d'après docs/REMOTE_CONTROL.md du dépôt LYNX SHARE.

Une connexion TCP sur la boucle locale par opération : poignée de main HMAC-SHA-256 mutuelle, une requête
JSON sur une ligne, une réponse, puis fermeture. Le client ne renvoie jamais une requête de lui-même.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import socket
import time
from collections.abc import Callable
from typing import Any

from lynx_mcp import discovery
from lynx_mcp.discovery import PROTOCOL, Discovery
from lynx_mcp.errors import LynxError

MAX_HANDSHAKE = 1024
MAX_MESSAGE = 1024 * 1024
CONNECT_TIMEOUT = 3.0
HANDSHAKE_TIMEOUT = 5.0
# LYNX abandonne une opération courte après 5 s et une longue (plugins, historique, document) après 60 s :
# on attend un peu plus, pour recevoir sa réponse plutôt que de créer nous-mêmes une incertitude.
RESPONSE_TIMEOUT = 75.0

READ_OPERATIONS = frozenset(
    {
        "api.describe",
        "status",
        "changes",
        "session.inspect",
        "device.state",
        "project.read",
        "pattern.notes",
        "plugin.inspect",
        "effect.catalog",
        "instrument.catalog",
        "playlist.inspect",
    }
)


class LynxClient:
    def __init__(self, locate: Callable[[], Discovery] = discovery.find) -> None:
        self._locate = locate

    def call(self, operation: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        """Exécute une opération et renvoie son champ `result`."""
        writes = operation not in READ_OPERATIONS
        try:
            request = json.dumps(
                {"op": operation, "args": args or {}}, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
        except ValueError as error:
            raise LynxError(f"Arguments impossibles à encoder en JSON : {error}", "invalid") from None
        if len(request) > MAX_MESSAGE:
            raise LynxError("Requête de plus de 1 Mio : la découper en plusieurs opérations.", "limit")

        record = self._locate()
        try:
            connection = socket.create_connection(("127.0.0.1", record.port), CONNECT_TIMEOUT)
        except OSError:
            raise LynxError("Connexion à LYNX impossible. Rien n'a été envoyé.", "connection") from None
        with connection:
            lines = _Lines(connection)
            try:
                _authenticate(connection, lines, record.token)
            except OSError:
                raise LynxError(
                    "LYNX n'a pas terminé la poignée de main. Rien n'a été envoyé.", "connection"
                ) from None
            try:
                connection.settimeout(HANDSHAKE_TIMEOUT)
                connection.sendall(request + b"\n")
                response = _parse(lines.read(MAX_MESSAGE, RESPONSE_TIMEOUT))
            except (OSError, ValueError):
                if writes:
                    raise LynxError(
                        "La réponse de LYNX s'est perdue : la modification a peut-être été appliquée. "
                        "Relire le projet avant toute autre écriture, sans la renvoyer à l'aveugle.",
                        "uncertain",
                        uncertain=True,
                    ) from None
                raise LynxError("La réponse de LYNX s'est perdue pendant une lecture.", "connection") from None

        if response.get("ok") is True and isinstance(response.get("result"), dict):
            return response["result"]
        raise LynxError(
            str(response.get("error", "Réponse inattendue de LYNX.")),
            str(response.get("code", "failed")),
            # Une réponse d'écriture sans verdict clair est traitée comme incertaine.
            uncertain=writes and response.get("uncertain", True) is not False,
        )


class _Lines:
    """Lecture ligne par ligne, bornée en taille et en temps."""

    def __init__(self, connection: socket.socket) -> None:
        self._connection = connection
        self._pending = bytearray()

    def read(self, limit: int, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        searched = 0
        while (end := self._pending.find(b"\n", searched)) < 0:
            searched = len(self._pending)
            if searched > limit:
                raise ValueError("trame trop longue")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            self._connection.settimeout(remaining)
            chunk = self._connection.recv(65536)
            if not chunk:
                raise ConnectionError("connexion fermée")
            self._pending += chunk
        if end > limit:
            raise ValueError("trame trop longue")
        line = bytes(self._pending[:end])
        del self._pending[: end + 1]
        return line


def _parse(line: bytes) -> dict[str, Any]:
    try:
        value = json.loads(line.decode("utf-8"))
    except RecursionError:
        raise ValueError("JSON trop imbriqué") from None
    if not isinstance(value, dict):
        raise ValueError("objet JSON attendu")
    return value


def _proof(token: str, role: str, client_nonce: str, server_nonce: str) -> str:
    message = f"{PROTOCOL}\n{role}\n{client_nonce}\n{server_nonce}"
    return hmac.new(token.encode("ascii"), message.encode("ascii"), hashlib.sha256).hexdigest()


def _authenticate(connection: socket.socket, lines: _Lines, token: str) -> None:
    refused = LynxError(
        "L'interlocuteur n'a pas prouvé qu'il est bien LYNX. Rien ne lui a été envoyé.", "authentication"
    )

    def send(frame: dict[str, str]) -> None:
        connection.sendall(json.dumps(frame, separators=(",", ":")).encode("ascii") + b"\n")

    def receive() -> dict[str, Any]:
        try:
            return _parse(lines.read(MAX_HANDSHAKE, HANDSHAKE_TIMEOUT))
        except ValueError:
            raise refused from None

    client_nonce = secrets.token_hex(16)
    send({"type": "hello", "protocol": PROTOCOL, "nonce": client_nonce})
    challenge = receive()
    server_nonce, server_proof = challenge.get("nonce"), challenge.get("proof")
    if (
        challenge.get("type") != "challenge"
        or challenge.get("protocol") != PROTOCOL
        or not isinstance(server_nonce, str)
        or not re.fullmatch(r"[0-9a-f]{32}", server_nonce)
        or not isinstance(server_proof, str)
        or not re.fullmatch(r"[0-9a-f]{64}", server_proof)
        or not hmac.compare_digest(server_proof, _proof(token, "server", client_nonce, server_nonce))
    ):
        raise refused
    send({"type": "auth", "proof": _proof(token, "client", client_nonce, server_nonce)})
    ready = receive()
    if ready.get("type") != "ready" or ready.get("protocol") != PROTOCOL:
        raise LynxError("LYNX a refusé l'authentification. Rien n'a été envoyé.", "authentication")

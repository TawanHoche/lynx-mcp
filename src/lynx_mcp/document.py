"""Lecture du document complet (`project.read`) : assemblage vérifié et navigation par pointeur JSON."""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass
from typing import Any

from lynx_mcp.errors import LynxError
from lynx_mcp.session import LynxSession

PAGE_BYTES = 65536
MAX_DOCUMENT_BYTES = 64 * 1024 * 1024
MAX_VIEW_CHARS = 20000
MAX_OUTLINE_ITEMS = 100


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    document_hash: str
    guard: str
    total_bytes: int
    document: Any


def fetch(session: LynxSession) -> Snapshot:
    """Lit toutes les pages d'un même instantané, puis contrôle taille et empreinte avant de décoder."""
    page = session.read("project.read", {"limit": PAGE_BYTES})
    snapshot_id, digest, total = page["snapshotId"], page["documentHash"], page["totalBytes"]
    if not 0 < total <= MAX_DOCUMENT_BYTES:
        raise LynxError("Taille de document inattendue.", "limit")
    content = bytearray()
    while True:
        if page["offset"] != len(content) or page["encoding"] != "base64":
            raise LynxError("Page de document inattendue ; relancer la lecture.", "failed")
        chunk = base64.b64decode(page["data"], validate=True)
        content += chunk
        if "nextOffset" not in page:
            break
        if not chunk or len(content) > total:
            raise LynxError("Page de document inattendue ; relancer la lecture.", "failed")
        page = session.read(
            "project.read",
            {
                "snapshotId": snapshot_id,
                "expectedDocumentHash": digest,
                "offset": len(content),
                "limit": PAGE_BYTES,
            },
        )
    if len(content) != total or hashlib.sha256(content).hexdigest() != digest:
        raise LynxError("Le document reçu ne correspond pas à son empreinte ; relancer la lecture.", "failed")
    return Snapshot(snapshot_id, digest, page["guard"], total, json.loads(content.decode("utf-8")))


def view(document: Any, pointer: str) -> dict[str, Any]:
    """Valeur à l'emplacement demandé, ou son plan si elle est trop longue pour être utile d'un bloc."""
    node = resolve(document, pointer)
    text = json.dumps(node, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= MAX_VIEW_CHARS:
        return {"pointer": pointer, "value": node}
    if isinstance(node, str):
        return {"pointer": pointer, "summary": _summary(node)}
    items = list(node.items()) if isinstance(node, dict) else list(enumerate(node))
    outline = {str(key): _summary(value) for key, value in items[:MAX_OUTLINE_ITEMS]}
    result = {"pointer": pointer, "tooLong": len(text), "outline": outline}
    if len(items) > MAX_OUTLINE_ITEMS:
        result["outlineOmitted"] = len(items) - MAX_OUTLINE_ITEMS
    return result


def resolve(document: Any, pointer: str) -> Any:
    """Pointeur JSON (RFC 6901) : "" désigne la racine, ~1 vaut / et ~0 vaut ~."""
    if pointer and not pointer.startswith("/"):
        raise LynxError("Un pointeur JSON commence par « / » (ou est vide pour la racine).", "invalid")
    node = document
    for raw in pointer.split("/")[1:]:
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and key in node:
            node = node[key]
        elif isinstance(node, list) and key.isascii() and key.isdigit() and int(key) < len(node):
            node = node[int(key)]
        else:
            raise LynxError(f"« {pointer} » n'existe pas dans le document (bloqué à « {key} »).", "invalid")
    return node


def _summary(value: Any) -> Any:
    if isinstance(value, dict):
        return f"objet, {len(value)} champs"
    if isinstance(value, list):
        return f"liste, {len(value)} éléments"
    if isinstance(value, str) and len(value) > 120:
        return f"texte, {len(value)} caractères : {value[:80]}…"
    return value

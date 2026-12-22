"""Localise et lit le fichier de découverte de LYNX (`control/connection.json`).

Ce fichier contient un jeton secret. Il n'est accepté que s'il s'agit d'un fichier ordinaire (ni lien
ni point de réanalyse) appartenant à l'utilisateur courant et lisible par lui seul. Les contrôles et la
lecture passent par le même descripteur, pour qu'un échange de fichier entre les deux soit sans effet.
"""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

from lynx_mcp.errors import LynxError

PROTOCOL = "lynx-control/1"
STORE_PACKAGE_PREFIX = "KA1WARE.LYNXSHARE_"
MAX_RECORD_BYTES = 16384

ACTIVATION_HELP = (
    "Ouvre LYNX SHARE, puis coche Options › Réglages généraux… › « Laisser d'autres applis de ce PC "
    "contrôler LYNX (API distante) »."
)


@dataclass(frozen=True)
class Discovery:
    port: int
    pid: int
    app_version: str
    # Le jeton n'apparaît jamais dans repr(), donc jamais dans une trace ou un journal.
    token: str = field(repr=False)


def candidate_paths() -> list[Path]:
    """Emplacements possibles du fichier, du plus explicite au plus général."""
    override = os.environ.get("LYNX_CONTROL_DISCOVERY")
    if override:
        path = Path(override)
        if not path.is_absolute():
            raise LynxError("LYNX_CONTROL_DISCOVERY doit être un chemin absolu.", "discovery")
        return [path]

    record = Path("LYNX") / "control" / "connection.json"
    if sys.platform == "win32":
        paths = []
        if local := os.environ.get("LOCALAPPDATA"):
            # Version Microsoft Store : le dossier Roaming est redirigé dans celui du paquet.
            packages = sorted(Path(local, "Packages").glob(STORE_PACKAGE_PREFIX + "*"))
            paths += [package / "LocalCache" / "Roaming" / record for package in packages]
        if roaming := os.environ.get("APPDATA"):
            paths.append(Path(roaming) / record)
        return paths
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Application Support" / record]
    return [Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / record]


def find() -> Discovery:
    """Renvoie la découverte du LYNX en cours d'exécution, ou explique pourquoi il est injoignable."""
    present = [path for path in candidate_paths() if os.path.lexists(path)]
    if not present:
        raise LynxError(
            "L'API distante de LYNX n'est pas active (aucun fichier de découverte). " + ACTIVATION_HELP,
            "not_running",
        )
    live = [record for record in map(load, present) if _is_lynx_process(record.pid)]
    if not live:
        raise LynxError(
            "Le fichier de découverte ne correspond à aucun LYNX en cours d'exécution. " + ACTIVATION_HELP,
            "not_running",
        )
    if len(live) > 1:
        raise LynxError(
            "Plusieurs LYNX ont leur API distante active : n'en garder qu'un ouvert, ou fixer "
            "LYNX_CONTROL_DISCOVERY.",
            "discovery",
        )
    return live[0]


def load(path: Path) -> Discovery:
    """Lit et valide un fichier de découverte privé."""
    try:
        raw = _read_private_windows(path) if sys.platform == "win32" else _read_private_posix(path)
    except OSError as error:
        raise LynxError(f"Fichier de découverte illisible ({error.strerror}).", "discovery") from None
    if len(raw) > MAX_RECORD_BYTES:
        raise _invalid("taille inattendue")
    try:
        record = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        # `from None` : le contenu du fichier (donc le jeton) ne doit pas suivre l'exception.
        raise _invalid("JSON illisible") from None
    if not isinstance(record, dict):
        raise _invalid("JSON inattendu")
    if record.get("protocol") != PROTOCOL:
        raise _invalid(f"protocole différent de {PROTOCOL}")
    if record.get("host") != "127.0.0.1":
        raise _invalid("adresse autre que 127.0.0.1")
    port, pid, token = record.get("port"), record.get("pid"), record.get("token")
    if type(port) is not int or not 0 < port < 65536:
        raise _invalid("port invalide")
    if type(pid) is not int or pid <= 0:
        raise _invalid("identifiant de processus invalide")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{64}", token):
        raise _invalid("jeton mal formé")
    return Discovery(port=port, pid=pid, app_version=str(record.get("appVersion", "")), token=token)


def _invalid(why: str) -> LynxError:
    return LynxError(f"Fichier de découverte refusé : {why}.", "discovery")


def _read_private_posix(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as file:
        status = os.fstat(file.fileno())
        if not stat.S_ISREG(status.st_mode):
            raise _invalid("ce n'est pas un fichier ordinaire")
        if status.st_uid != os.geteuid() or status.st_mode & 0o077:
            raise _invalid("il n'est pas réservé à l'utilisateur courant")
        return file.read(MAX_RECORD_BYTES + 1)


def _read_private_windows(path: Path) -> bytes:
    import ntsecuritycon
    import pywintypes
    import win32api
    import win32con
    import win32file
    import win32security

    try:
        handle = win32file.CreateFile(
            str(path),
            win32con.GENERIC_READ | win32con.READ_CONTROL,
            win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE | win32con.FILE_SHARE_DELETE,
            None,
            win32con.OPEN_EXISTING,
            win32file.FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
    except pywintypes.error as error:
        raise LynxError(f"Fichier de découverte illisible ({error.strerror}).", "discovery") from None
    try:
        attributes = win32file.GetFileInformationByHandle(handle)[0]
        if attributes & (win32con.FILE_ATTRIBUTE_REPARSE_POINT | win32con.FILE_ATTRIBUTE_DIRECTORY):
            raise _invalid("ce n'est pas un fichier ordinaire")

        process_token = win32security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)
        user = win32security.GetTokenInformation(process_token, win32security.TokenUser)[0]
        security = win32security.GetSecurityInfo(
            handle,
            win32security.SE_FILE_OBJECT,
            win32security.OWNER_SECURITY_INFORMATION | win32security.DACL_SECURITY_INFORMATION,
        )
        dacl = security.GetSecurityDescriptorDacl()
        control, _ = security.GetSecurityDescriptorControl()
        private = (
            security.GetSecurityDescriptorOwner() == user
            and dacl is not None
            and control & win32security.SE_DACL_PROTECTED
            and dacl.GetAceCount() > 0
            and all(
                ace[0][0] == ntsecuritycon.ACCESS_ALLOWED_ACE_TYPE and ace[2] == user
                for ace in (dacl.GetAce(index) for index in range(dacl.GetAceCount()))
            )
        )
        if not private:
            raise _invalid("il n'est pas réservé à l'utilisateur courant")
        return bytes(win32file.ReadFile(handle, MAX_RECORD_BYTES + 1)[1])
    finally:
        handle.Close()


def _is_lynx_process(pid: int) -> bool:
    """Un fichier resté après un plantage ne doit pas nous envoyer vers un processus étranger."""
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    query_limited_information = 0x1000
    process = kernel32.OpenProcess(query_limited_information, False, pid)
    if not process:
        return False
    try:
        size = wintypes.DWORD(32768)
        image = ctypes.create_unicode_buffer(size.value)
        if not kernel32.QueryFullProcessImageNameW(process, 0, image, ctypes.byref(size)):
            return False
        return Path(image.value).name.lower().startswith("lynx")
    finally:
        kernel32.CloseHandle(process)

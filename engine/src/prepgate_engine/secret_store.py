# SPDX-License-Identifier: Apache-2.0
"""Secret stores. The per-workspace key never leaves the engine."""

import os
import re
import secrets
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol, runtime_checkable

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.logging_setup import LogEvent, log_event

KEY_BYTES = 32
ENV_PREFIX = "PREPGATE_WORKSPACE_KEY_"
_WORKSPACE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


@runtime_checkable
class SecretStore(Protocol):
    def get_workspace_key(self, workspace_id: str) -> bytes: ...


def check_workspace_id(workspace_id: str) -> None:
    """Lower-case letters, digits and hyphens. It ends up in a file name and a variable name."""
    if not isinstance(workspace_id, str) or not _WORKSPACE_ID.fullmatch(workspace_id):
        raise EngineError(ErrorCode.WORKSPACE_ID_INVALID)


def _decode(text: str) -> bytes:
    try:
        key = bytes.fromhex(text.strip())
    except ValueError:
        key = b""
    # One repeated byte is what a placeholder or a wiped file looks like.
    if len(key) < KEY_BYTES or len(set(key)) == 1:
        raise EngineError(ErrorCode.SECRET_INVALID)
    return key


class EnvSecretStore:
    """Reads `PREPGATE_WORKSPACE_KEY_<ID>` as hex. The id is upper-cased, `-` becomes `_`."""

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = os.environ if environ is None else environ

    def get_workspace_key(self, workspace_id: str) -> bytes:
        check_workspace_id(workspace_id)
        value = self._environ.get(ENV_PREFIX + workspace_id.upper().replace("-", "_"))
        if value is None:
            raise EngineError(ErrorCode.SECRET_MISSING)
        return _decode(value)


class KeyFileSecretStore:
    """One hex key file per workspace, for CLI use. Created on first use."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def get_workspace_key(self, workspace_id: str) -> bytes:
        check_workspace_id(workspace_id)
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if stat.S_IMODE(self._directory.stat().st_mode) & 0o022:
            raise EngineError(ErrorCode.SECRET_DIR_PERMISSIONS)
        path = self._directory / f"{workspace_id}.key"
        if not path.exists():
            self._create(path, workspace_id)
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            raise EngineError(ErrorCode.SECRET_FILE_PERMISSIONS)
        return _decode(path.read_text(encoding="ascii", errors="replace"))

    def _create(self, path: Path, workspace_id: str) -> None:
        """Write the whole key under a temporary name, then link it into place.

        No reader can see an empty or half-written key file. If another run links its
        key first, that key wins and this one is thrown away.
        """
        temporary = self._directory / f".{workspace_id}.{secrets.token_hex(8)}.tmp"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w", encoding="ascii") as handle:
                handle.write(secrets.token_bytes(KEY_BYTES).hex())
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, path)
            except FileExistsError:
                return
        finally:
            temporary.unlink(missing_ok=True)
        log_event(LogEvent.WORKSPACE_KEY_CREATED)


def default_secret_store(
    workspace_id: str, environ: Mapping[str, str] | None = None
) -> SecretStore:
    """The env store when the workspace has a key variable. Otherwise a local key file.

    The key file folder is `PREPGATE_KEY_DIR`, or `~/.prepgate/keys`. It is never the
    run folder: the key must stay out of the bundle.
    """
    environ = os.environ if environ is None else environ
    if ENV_PREFIX + workspace_id.upper().replace("-", "_") in environ:
        return EnvSecretStore(environ)
    directory = environ.get("PREPGATE_KEY_DIR") or os.path.expanduser("~/.prepgate/keys")
    return KeyFileSecretStore(Path(directory))

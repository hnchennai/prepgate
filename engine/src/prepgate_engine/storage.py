# SPDX-License-Identifier: Apache-2.0
"""Storage adapters. The engine reads and writes files only through these."""

import hashlib
import os
import secrets
import stat
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Protocol, runtime_checkable

from prepgate_engine.errors import EngineError, ErrorCode


@runtime_checkable
class StorageAdapter(Protocol):
    """Keys are relative POSIX paths such as `lineage.jsonl` or `raw/tape.csv`."""

    def read_bytes(self, key: str) -> bytes: ...
    def open_read(self, key: str) -> BinaryIO: ...
    def write_bytes(self, key: str, data: bytes, *, overwrite: bool = False) -> None: ...
    def exists(self, key: str) -> bool: ...
    def delete(self, key: str) -> None: ...
    def list(self, prefix: str = "") -> list[str]: ...
    def size(self, key: str) -> int: ...
    def sha256(self, key: str) -> str: ...
    # The key's own name, links not followed: for deleting the raw input (slice 5a).
    def identity(self, key: str) -> tuple[int, int, int] | None: ...
    def sha256_open(self, key: str, identity: tuple[int, int, int]) -> tuple[str, int] | None: ...
    def lexists(self, key: str) -> bool: ...
    def unlink_exact(self, key: str) -> None: ...


def _link_into_place(temporary: Path, path: Path) -> bool:
    """Give the finished temporary file its real name, unless that name is taken.

    A hard link fails if the name exists, which makes this safe against a second writer.
    A file system without hard links gets a check and a rename instead.
    """
    try:
        os.link(temporary, path)
    except FileExistsError:
        return False
    except OSError:
        if path.exists():
            return False
        os.replace(temporary, path)
    return True


class LocalFolderStorage:
    """Files under one root folder. A key that would leave the root is refused.

    Keys use forward slashes. A backslash is refused, so a key means the same on any system.
    """

    def __init__(self, root: Path) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.root = root.resolve()

    def _path(self, key: str) -> Path:
        refused = EngineError(ErrorCode.STORAGE_PATH_ESCAPE)
        if not isinstance(key, str) or not key or "\x00" in key or "\\" in key:
            raise refused
        pure = PurePosixPath(key)
        if pure.is_absolute() or ".." in pure.parts:
            raise refused
        # resolve() follows symlinks, so a link that leads out of the root is caught too.
        path = (self.root / pure).resolve()
        if path == self.root or not path.is_relative_to(self.root):
            raise refused
        return path

    def _unresolved(self, key: str) -> Path:
        """The key's own name under the root. Its folder is resolved, its last part is not,
        so a link in that place is seen as a link and never followed."""
        refused = EngineError(ErrorCode.STORAGE_PATH_ESCAPE)
        if not isinstance(key, str) or not key or "\x00" in key or "\\" in key:
            raise refused
        pure = PurePosixPath(key)
        if pure.is_absolute() or ".." in pure.parts or pure.name in ("", "."):
            raise refused
        parent = (self.root / pure.parent).resolve()
        if not parent.is_relative_to(self.root):
            raise refused
        return parent / pure.name

    def identity(self, key: str) -> tuple[int, int, int] | None:
        """Device, inode and link count of the key's own name, links not followed. None
        when nothing is there or it is not a regular file (a link, a folder)."""
        try:
            found = os.lstat(self._unresolved(key))
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(found.st_mode):
            return None
        return found.st_dev, found.st_ino, found.st_nlink

    def sha256_open(self, key: str, identity: tuple[int, int, int]) -> tuple[str, int] | None:
        """SHA-256 and size of the key's own name, read from one open file that is that
        identity (device and inode). The name is opened without following a link, and the
        open file is checked, so a rename over the name cannot swap what is hashed. None
        when the name is a link or not that file (fix round 2 of slice 5a, R2)."""
        try:
            handle = os.open(self._unresolved(key), os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return None
        try:
            found = os.fstat(handle)
            if not stat.S_ISREG(found.st_mode) or (found.st_dev, found.st_ino) != identity[:2]:
                return None
            digest = hashlib.sha256()
            for chunk in iter(lambda: os.read(handle, 1024 * 1024), b""):
                digest.update(chunk)
            return digest.hexdigest(), found.st_size
        finally:
            os.close(handle)

    def lexists(self, key: str) -> bool:
        """True when anything is at the key's own name, a dangling link included."""
        return os.path.lexists(self._unresolved(key))

    def unlink_exact(self, key: str) -> None:
        """Remove the key's own name. A link is removed itself, never its target."""
        os.unlink(self._unresolved(key))

    def _existing(self, key: str) -> Path:
        path = self._path(key)
        if not path.is_file():
            raise EngineError(ErrorCode.STORAGE_NOT_FOUND)
        return path

    def read_bytes(self, key: str) -> bytes:
        return self._existing(key).read_bytes()

    def open_read(self, key: str) -> BinaryIO:
        return self._existing(key).open("rb")

    def write_bytes(self, key: str, data: bytes, *, overwrite: bool = False) -> None:
        """Write all of `data` or nothing. An existing file is kept unless `overwrite`.

        The bytes go to a temporary file in the same folder, are synced, and then move
        into place in one step.
        """
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        exists = False
        try:
            with temporary.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if overwrite:
                os.replace(temporary, path)
            else:
                exists = not _link_into_place(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        if exists:
            raise EngineError(ErrorCode.STORAGE_EXISTS)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)

    def list(self, prefix: str = "") -> list[str]:
        base = self._path(prefix) if prefix else self.root
        if not base.is_dir():
            return []
        return sorted(
            path.relative_to(self.root).as_posix()
            for path in base.rglob("*")
            if path.is_file() and not path.is_symlink()
        )

    def size(self, key: str) -> int:
        return self._existing(key).stat().st_size

    def sha256(self, key: str) -> str:
        digest = hashlib.sha256()
        with self._existing(key).open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

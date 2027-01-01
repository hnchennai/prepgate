# SPDX-License-Identifier: Apache-2.0
"""Storage adapters. The engine reads and writes files only through these."""

import errno
import hashlib
import os
import secrets
import stat
from collections.abc import Callable
from enum import Enum
from pathlib import Path, PurePosixPath
from typing import BinaryIO, NamedTuple, Protocol, runtime_checkable

from prepgate_engine.errors import EngineError, ErrorCode


class Hashed(NamedTuple):
    """A file's SHA-256 and size, and the file itself, still open. Close it."""

    sha256: str
    size: int
    file: BinaryIO


class Fate(Enum):
    """What became of an open file after a try to unlink its name (fix round 6, C2)."""

    GONE = "gone"  # it has no name left: the only one that is a deletion
    THERE = "there"  # the name is taken, by this file or another
    MOVED = "moved"  # the name is free, and the file still has another
    NOT_KNOWN = "not_known"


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
    def sha256_open(self, key: str, identity: tuple[int, int, int]) -> Hashed | None: ...

    # What says that the raw input is gone, and which folder it was in (slice 5b).
    root_id: tuple[int, int] | None

    def absent(self, key: str) -> bool | None: ...
    def fate(self, key: str, file: BinaryIO, *, unlinked: bool) -> Fate: ...
    def unlink_exact(self, key: str) -> None: ...


def sync_folder(folder: Path) -> None:
    """Sync a folder, so a rename in it survives a crash. A system that cannot open a
    folder for this skips it."""
    try:
        handle = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(handle)
    finally:
        os.close(handle)


def read_small(path: Path, limit: int) -> bytes:
    """The bytes of a small record. Only a regular file is read, opened once without
    following a link and without waiting, so a named pipe in its place holds nobody up.
    `FileNotFoundError` when nothing is there, `OSError` for anything else: a link, a
    folder, a pipe, a file over `limit`."""
    handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(handle, "rb") as file:
        found = os.fstat(handle)
        if not stat.S_ISREG(found.st_mode) or found.st_size > limit:
            raise OSError(errno.EINVAL, "not a small regular file")
        data = file.read(limit + 1)
    if len(data) > limit:
        raise OSError(errno.EFBIG, "grew while it was read")
    return data


def _names_left(file: BinaryIO) -> int | None:
    """The link count of an open file. None when the system no longer says."""
    try:
        return os.fstat(file.fileno()).st_nlink
    except OSError:
        return None


def _has_one_name_only(file: BinaryIO) -> bool:
    """Whether the disk lets a file have one name at most. Measured on a Mac: these are the
    disks that keep a link count of 1 for a deleted file. The disk itself is asked. A test
    file would not do: a program that moves every new file takes that one too. False when
    there is no answer, so nothing is then called gone that may not be."""
    try:
        return os.fpathconf(file.fileno(), "PC_LINK_MAX") == 1
    except (OSError, ValueError):
        return False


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
        # Device and inode of the root. A disk that goes leaves another folder at its path.
        self.root_id = self._id_of_root()

    def _id_of_root(self) -> tuple[int, int] | None:
        try:
            found = os.stat(self.root)
        except OSError:
            return None
        return found.st_dev, found.st_ino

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

    def sha256_open(self, key: str, identity: tuple[int, int, int]) -> Hashed | None:
        """SHA-256 and size of the key's own name, read from one open file that is that
        identity (device and inode). The name is opened without following a link, and the
        open file is checked, so a rename over the name cannot swap what is hashed. None
        when the name is a link or not that file (fix round 2 of slice 5a, R2). The file
        stays open, so `fate` can ask it whether it went (slice 5b, fix round 6)."""
        try:
            handle = os.open(self._unresolved(key), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return None
        file = os.fdopen(handle, "rb", buffering=0)
        try:
            found = os.fstat(handle)
            if not stat.S_ISREG(found.st_mode) or (found.st_dev, found.st_ino) != identity[:2]:
                file.close()
                return None
            digest = hashlib.sha256()
            for chunk in iter(lambda: os.read(handle, 1024 * 1024), b""):
                digest.update(chunk)
        except BaseException:
            file.close()
            raise
        return Hashed(digest.hexdigest(), found.st_size, file)

    def absent(self, key: str) -> bool | None:
        """Whether nothing is at a name right under the root, not even a dangling link.
        True only when the name is not found in the root itself: a folder that can be
        read, and the same one as when this storage was made. None when that is not known:
        no permission, an I/O error, a disk that went (slice 5b, fix round 5)."""
        path = self._unresolved(key)
        try:
            handle = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return None
        try:
            found = os.fstat(handle)
            if path.parent != self.root or (found.st_dev, found.st_ino) != self.root_id:
                return None
            os.stat(path.name, dir_fd=handle, follow_symlinks=False)
        except FileNotFoundError:
            return True
        except OSError:
            return None
        finally:
            os.close(handle)
        return False

    def fate(self, key: str, file: BinaryIO, *, unlinked: bool) -> Fate:
        """What became of the open `file` that `key` named, after a try to unlink that name.
        `unlinked` is whether the unlink returned. The name alone does not say: another
        program can move the file at that moment. The open file does, by its link count
        (slice 5b, fix round 6, C2).

        Some file systems never count down to 0 (exFAT and FAT32 on a Mac). There a file has
        one name only, so the name decides, and only when the unlink itself reported success."""
        absent = self.absent(key)
        if absent is None:
            return Fate.NOT_KNOWN
        if not absent:
            return Fate.THERE
        if _names_left(file) == 0 or (unlinked and _has_one_name_only(file)):
            return Fate.GONE
        return Fate.MOVED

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

    def write_bytes(
        self,
        key: str,
        data: bytes,
        *,
        overwrite: bool = False,
        check: Callable[[bytes], None] | None = None,
    ) -> None:
        """Write all of `data` or nothing. An existing file is kept unless `overwrite`.

        The bytes go to a temporary file in the same folder, are synced, and then move
        into place in one step. `check`, when given, reads the temporary file's bytes
        back before the move: whatever it raises stops the write, and the file in place
        is left as it was. After a replace the folder is synced too, so the rename
        itself is on disk. A link at the key's own name is replaced itself. Nothing is
        ever written through it.
        """
        path = self._unresolved(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        exists = False
        try:
            with temporary.open("xb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            if check is not None:
                check(temporary.read_bytes())
            if overwrite:
                os.replace(temporary, path)
                sync_folder(path.parent)
            else:
                exists = not _link_into_place(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        if exists:
            raise EngineError(ErrorCode.STORAGE_EXISTS)

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def delete(self, key: str) -> None:
        """Remove the key's own name, if it is there. A link is removed, never its target."""
        self._unresolved(key).unlink(missing_ok=True)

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

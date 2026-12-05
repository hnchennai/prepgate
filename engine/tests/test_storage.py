# SPDX-License-Identifier: Apache-2.0
import hashlib
from pathlib import Path

import pytest

from prepgate_engine.errors import EngineError
from prepgate_engine.storage import LocalFolderStorage, StorageAdapter


@pytest.fixture
def storage(tmp_path: Path) -> LocalFolderStorage:
    return LocalFolderStorage(tmp_path / "root")


def test_local_folder_storage_satisfies_the_protocol(storage: LocalFolderStorage) -> None:
    assert isinstance(storage, StorageAdapter)


def test_round_trip(storage: LocalFolderStorage) -> None:
    assert not storage.exists("a/b.bin")
    storage.write_bytes("a/b.bin", b"hello")
    assert storage.exists("a/b.bin")
    assert storage.read_bytes("a/b.bin") == b"hello"
    assert storage.size("a/b.bin") == 5
    assert storage.sha256("a/b.bin") == hashlib.sha256(b"hello").hexdigest()
    with storage.open_read("a/b.bin") as handle:
        assert handle.read() == b"hello"


def test_list_is_recursive_sorted_and_relative(storage: LocalFolderStorage) -> None:
    storage.write_bytes("z.txt", b"1")
    storage.write_bytes("sub/b.txt", b"2")
    storage.write_bytes("sub/a.txt", b"3")
    assert storage.list() == ["sub/a.txt", "sub/b.txt", "z.txt"]
    assert storage.list("sub") == ["sub/a.txt", "sub/b.txt"]
    assert storage.list("missing") == []


def test_delete_removes_the_file_and_is_safe_to_repeat(storage: LocalFolderStorage) -> None:
    storage.write_bytes("gone.txt", b"x")
    storage.delete("gone.txt")
    assert not storage.exists("gone.txt")
    storage.delete("gone.txt")


@pytest.mark.parametrize(
    "key",
    [
        "../outside.txt",
        "a/../../outside.txt",
        "/etc/hosts",
        "..",
        "",
        ".",
        "a/./../../x",
        "a\x00b",
        "a\\b.txt",
        "..\\outside.txt",
    ],
    ids=[
        "parent",
        "nested_parent",
        "absolute",
        "dotdot",
        "empty",
        "dot",
        "mixed",
        "nul",
        "backslash",
        "backslash_parent",
    ],
)
@pytest.mark.parametrize(
    "method",
    ["read_bytes", "open_read", "write_bytes", "exists", "delete", "size", "sha256", "list"],
)
def test_paths_that_escape_the_root_are_refused(
    storage: LocalFolderStorage, tmp_path: Path, key: str, method: str
) -> None:
    (tmp_path / "outside.txt").write_bytes(b"outside")
    if method == "list" and key in ("", "."):
        pytest.skip("an empty prefix means the whole root")
    args = (key, b"data") if method == "write_bytes" else (key,)
    with pytest.raises(EngineError) as caught:
        getattr(storage, method)(*args)
    assert caught.value.code == "STORAGE_PATH_ESCAPE"
    assert (tmp_path / "outside.txt").read_bytes() == b"outside"


def test_symlink_out_of_the_root_is_refused(storage: LocalFolderStorage, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_bytes(b"outside")
    (storage.root / "link").symlink_to(outside)
    with pytest.raises(EngineError) as caught:
        storage.read_bytes("link/secret.txt")
    assert caught.value.code == "STORAGE_PATH_ESCAPE"
    with pytest.raises(EngineError):
        storage.write_bytes("link/new.txt", b"x")
    assert not (outside / "new.txt").exists()


def test_refusal_does_not_echo_the_key(storage: LocalFolderStorage) -> None:
    with pytest.raises(EngineError) as caught:
        storage.read_bytes("../MARKER-NAME.csv")
    assert "MARKER-NAME" not in str(caught.value)


def test_missing_file_is_a_safe_engine_error(storage: LocalFolderStorage) -> None:
    with pytest.raises(EngineError) as caught:
        storage.read_bytes("MARKER-NAME.csv")
    assert caught.value.code == "STORAGE_NOT_FOUND"
    assert "MARKER-NAME" not in str(caught.value)


# --- N2 ---


def test_write_refuses_to_overwrite_unless_asked(storage: LocalFolderStorage) -> None:
    storage.write_bytes("a.txt", b"first")
    with pytest.raises(EngineError) as caught:
        storage.write_bytes("a.txt", b"second")
    assert caught.value.code == "STORAGE_EXISTS"
    assert storage.read_bytes("a.txt") == b"first"

    storage.write_bytes("a.txt", b"third", overwrite=True)
    assert storage.read_bytes("a.txt") == b"third"
    assert storage.list() == ["a.txt"], "no temporary file is left behind"


@pytest.mark.parametrize("overwrite", [False, True])
def test_write_is_all_or_nothing(
    storage: LocalFolderStorage, monkeypatch: pytest.MonkeyPatch, overwrite: bool
) -> None:
    """The bytes go to a temporary file in the same folder and move into place at the end."""
    import os

    if overwrite:
        storage.write_bytes("sub/a.txt", b"old")
    seen: list[bytes] = []

    def failing_move(source: object, target: object) -> None:
        seen.append(Path(str(source)).read_bytes())
        assert Path(str(source)).parent == Path(str(target)).parent
        raise OSError("disk trouble")

    monkeypatch.setattr(os, "replace", failing_move)
    monkeypatch.setattr(os, "link", failing_move)
    with pytest.raises(OSError, match="disk trouble"):
        storage.write_bytes("sub/a.txt", b"new content", overwrite=overwrite)

    assert seen[0] == b"new content", "the temporary file was complete before the move"
    assert storage.list() == (["sub/a.txt"] if overwrite else [])
    if overwrite:
        assert storage.read_bytes("sub/a.txt") == b"old"

# SPDX-License-Identifier: Apache-2.0
import io
import stat
from pathlib import Path

import pytest

from prepgate_engine.errors import EngineError
from prepgate_engine.logging_setup import setup_logging
from prepgate_engine.secret_store import EnvSecretStore, KeyFileSecretStore, SecretStore

VARIED_KEY = bytes(range(32))


def test_both_stores_satisfy_the_protocol(tmp_path: Path) -> None:
    assert isinstance(KeyFileSecretStore(tmp_path), SecretStore)
    assert isinstance(EnvSecretStore({}), SecretStore)


def test_key_file_is_created_on_first_use_with_mode_0600(tmp_path: Path) -> None:
    store = KeyFileSecretStore(tmp_path / "keys")
    key = store.get_workspace_key("ws-one")

    key_file = tmp_path / "keys" / "ws-one.key"
    assert len(key) == 32
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert stat.S_IMODE((tmp_path / "keys").stat().st_mode) == 0o700


def test_key_file_gives_the_same_key_again_and_another_per_workspace(tmp_path: Path) -> None:
    store = KeyFileSecretStore(tmp_path)
    first = store.get_workspace_key("ws-one")
    assert KeyFileSecretStore(tmp_path).get_workspace_key("ws-one") == first
    assert store.get_workspace_key("ws-two") != first


def test_key_file_with_loose_permissions_is_refused(tmp_path: Path) -> None:
    store = KeyFileSecretStore(tmp_path)
    store.get_workspace_key("ws-one")
    (tmp_path / "ws-one.key").chmod(0o644)
    with pytest.raises(EngineError) as caught:
        store.get_workspace_key("ws-one")
    assert caught.value.code == "SECRET_FILE_PERMISSIONS"


def test_damaged_key_file_is_refused_without_echoing_it(tmp_path: Path) -> None:
    store = KeyFileSecretStore(tmp_path)
    store.get_workspace_key("ws-one")
    (tmp_path / "ws-one.key").write_text("MARKER-not-hex")
    with pytest.raises(EngineError) as caught:
        store.get_workspace_key("ws-one")
    assert caught.value.code == "SECRET_INVALID"
    assert "MARKER" not in str(caught.value)


@pytest.mark.parametrize("workspace_id", ["", "../ws", "a/b", "WS", "ws_one", "a" * 65, "-ws", "."])
def test_unsafe_workspace_ids_are_refused(tmp_path: Path, workspace_id: str) -> None:
    for store in (KeyFileSecretStore(tmp_path / "keys"), EnvSecretStore({})):
        with pytest.raises(EngineError) as caught:
            store.get_workspace_key(workspace_id)
        assert caught.value.code == "WORKSPACE_ID_INVALID"
    assert not (tmp_path / "ws.key").exists()


def test_env_store_reads_a_hex_key() -> None:
    store = EnvSecretStore({"PREPGATE_WORKSPACE_KEY_WS_ONE": VARIED_KEY.hex()})
    assert store.get_workspace_key("ws-one") == VARIED_KEY


def test_env_store_missing_key() -> None:
    with pytest.raises(EngineError) as caught:
        EnvSecretStore({}).get_workspace_key("ws-one")
    assert caught.value.code == "SECRET_MISSING"


@pytest.mark.parametrize(
    "value",
    ["zz" * 32, VARIED_KEY.hex()[:-2], "", "ab" * 32, "00" * 32],
    ids=["not_hex", "too_short", "empty", "one_repeated_byte", "all_zero"],
)
def test_env_store_bad_key_is_refused_without_echoing_it(value: str) -> None:
    with pytest.raises(EngineError) as caught:
        EnvSecretStore({"PREPGATE_WORKSPACE_KEY_WS_ONE": value}).get_workspace_key("ws-one")
    assert caught.value.code == "SECRET_INVALID"
    assert value == "" or value not in str(caught.value)


def test_key_never_appears_in_logs_output_or_repr(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    log = io.StringIO()
    setup_logging(stream=log)
    file_store = KeyFileSecretStore(tmp_path)
    env_store = EnvSecretStore({"PREPGATE_WORKSPACE_KEY_WS_ONE": VARIED_KEY.hex()})
    keys = [file_store.get_workspace_key("ws-one"), env_store.get_workspace_key("ws-one")]

    captured = capfd.readouterr()
    everything = log.getvalue() + captured.out + captured.err + repr(file_store) + repr(env_store)
    assert "workspace_key_created" in log.getvalue(), "the creation is logged, without the key"
    for key in keys:
        assert key.hex() not in everything.lower()
        assert repr(key) not in everything


# --- N1 ---


def test_key_file_appears_complete_or_not_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file is written under a temporary name and linked into place when it is whole."""
    import os

    seen: list[tuple[int, bool]] = []
    real_link = os.link

    def watching_link(source: object, target: object) -> None:
        seen.append((len(Path(str(source)).read_text()), Path(str(target)).exists()))
        real_link(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "link", watching_link)
    KeyFileSecretStore(tmp_path / "keys").get_workspace_key("ws-one")

    assert seen == [(64, False)], "linked once, with all 64 hex characters already written"
    assert [p.name for p in (tmp_path / "keys").iterdir()] == ["ws-one.key"]


def test_losing_the_creation_race_uses_the_other_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    keys = tmp_path / "keys"
    real_link = os.link

    def other_run_wins(source: object, target: object) -> None:
        Path(str(target)).write_text(VARIED_KEY.hex())
        Path(str(target)).chmod(0o600)
        real_link(source, target)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "link", other_run_wins)
    assert KeyFileSecretStore(keys).get_workspace_key("ws-one") == VARIED_KEY
    assert [p.name for p in keys.iterdir()] == ["ws-one.key"]


@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777, 0o720])
def test_key_folder_that_others_can_write_is_refused(tmp_path: Path, mode: int) -> None:
    keys = tmp_path / "keys"
    store = KeyFileSecretStore(keys)
    store.get_workspace_key("ws-one")
    keys.chmod(mode)
    try:
        for workspace in ("ws-one", "ws-new"):
            with pytest.raises(EngineError) as caught:
                store.get_workspace_key(workspace)
            assert caught.value.code == "SECRET_DIR_PERMISSIONS"
        assert not (keys / "ws-new.key").exists()
    finally:
        keys.chmod(0o700)


def test_key_file_of_one_repeated_byte_is_refused(tmp_path: Path) -> None:
    store = KeyFileSecretStore(tmp_path)
    store.get_workspace_key("ws-one")
    (tmp_path / "ws-one.key").write_text("7f" * 32)
    with pytest.raises(EngineError) as caught:
        store.get_workspace_key("ws-one")
    assert caught.value.code == "SECRET_INVALID"

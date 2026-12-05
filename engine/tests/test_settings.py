# SPDX-License-Identifier: Apache-2.0
"""The engine's own config files load into typed settings, and bad ones are refused."""

import shutil
from pathlib import Path

import pytest

from helpers import REPO_CONFIG
from prepgate_engine.config import load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.settings import (
    DICTIONARY_FILE,
    INGEST_FILE,
    MIN_GROUP_FLOOR,
    PARSING_FILE,
    PROFILE_FILE,
    load_dictionary,
    load_ingest_settings,
    load_parsing_settings,
    load_profile_settings,
)


@pytest.fixture
def config_copy(tmp_path: Path) -> Path:
    return Path(shutil.copytree(REPO_CONFIG, tmp_path / "config"))


def edit(folder: Path, relative: str, old: str, new: str) -> None:
    path = folder / relative
    text = path.read_text(encoding="utf-8")
    assert old in text, "the text to replace is not in the file"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_repo_config_loads_into_settings() -> None:
    config = load_config(REPO_CONFIG)
    ingest = load_ingest_settings(config)
    assert (ingest.max_bytes, ingest.max_rows, ingest.max_columns) == (52428800, 500000, 1000)
    assert list(ingest.delimiters) == ["comma", "semicolon", "tab", "pipe"]
    assert ingest.delimiters["tab"] == "\t"
    assert ingest.preamble_policy == "leave_out"
    parsing = load_parsing_settings(config)
    assert parsing.null_markers == ("na", "-", "null")
    assert [fmt.label for fmt in parsing.date_formats][:2] == ["dmy_dash", "dmy_slash"]
    assert parsing.window_past_years == 60
    profile = load_profile_settings(config)
    assert (profile.min_group_size, profile.min_rows_for_counts) == (10, 100)
    assert MIN_GROUP_FLOOR == 5


def test_role_dictionary_loads_with_string_keys_only_and_unique_synonyms() -> None:
    dictionary = load_dictionary(load_config(REPO_CONFIG))
    assert len(dictionary.roles) == 42
    synonyms = [synonym for role in dictionary.roles for synonym in role.synonyms]
    assert len(synonyms) == len(set(synonyms)) == 473
    assert dictionary.token_aliases["no"] == "number", "a bare YAML no must stay a string"
    assert "on" in dictionary.stop_tokens
    core = {role.id for role in dictionary.roles if role.core_credit_model}
    assert core == {
        "loan_id",
        "product",
        "disbursal_date",
        "sanctioned_amount",
        "interest_rate",
        "tenure",
    }
    assert {role.id for role in dictionary.roles if role.protected} == {
        "gender",
        "religion",
        "caste",
        "marital_status",
    }
    assert {role.id for role in dictionary.roles if role.leakage_suspect} == {
        "write_off_date",
        "collection_status",
        "closure_date",
        "settlement_flag",
    }


def test_starting_values_are_marked_for_the_owner() -> None:
    text = (REPO_CONFIG / DICTIONARY_FILE).read_text(encoding="utf-8")
    for line in text.splitlines():
        flagged = any(
            key in line
            for key in ("core_credit_model: true", "protected: true", "leakage_suspect: true")
        )
        if flagged and not line.lstrip().startswith("#"):
            assert "starting value, owner to confirm" in line, line


@pytest.mark.parametrize(
    ("relative", "old", "new"),
    [
        (DICTIONARY_FILE, '"no": number', "no: number"),  # a YAML boolean as a key
        (
            DICTIONARY_FILE,
            "synonyms: [gender,",
            "synonyms: [pan, gender,",
        ),  # one synonym, two roles
        (DICTIONARY_FILE, "expected_type: id", "expected_type: shape"),
        (INGEST_FILE, "max_rows: 500000", "max_rows: lots"),
        (INGEST_FILE, "preamble_policy: leave_out", "preamble_policy: drop"),
        (PARSING_FILE, "type_share_min: 0.95", "type_share_min: 1.5"),
        (PARSING_FILE, "gate: '^\\d{1,2}-\\d{1,2}-\\d{4}$'", "gate: '^(\\d{1,2}'"),
        (PROFILE_FILE, "min_group_size: 10", "min_group_size: 0"),
        # Fix round 1, S3: a floor of 5 in code, so a config edit cannot switch the guard off.
        (PROFILE_FILE, "min_group_size: 10", "min_group_size: 4"),
    ],
)
def test_a_wrong_value_in_config_is_refused_with_a_fixed_message(
    config_copy: Path, relative: str, old: str, new: str, capfd: pytest.CaptureFixture[str]
) -> None:
    edit(config_copy, relative, old, new)
    config = load_config(config_copy)
    loaders = {
        DICTIONARY_FILE: load_dictionary,
        INGEST_FILE: load_ingest_settings,
        PARSING_FILE: load_parsing_settings,
        PROFILE_FILE: load_profile_settings,
    }
    with pytest.raises(EngineError) as caught:
        loaders[relative](config)
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_a_missing_config_file_is_refused(config_copy: Path) -> None:
    (config_copy / INGEST_FILE).unlink()
    with pytest.raises(EngineError) as caught:
        load_ingest_settings(load_config(config_copy))
    assert caught.value.code is ErrorCode.CONFIG_FILE_NEEDED


def test_null_markers_date_formats_and_grouping_patterns_have_one_home() -> None:
    """Decision: these three lists live in parsing.yaml only. A second list would drift."""
    homes: dict[str, list[str]] = {"null_markers": [], "grouping_patterns": [], "formats": []}
    for path in sorted(REPO_CONFIG.rglob("*.yaml")):
        text = path.read_text(encoding="utf-8")
        for key in homes:
            if any(line.strip().startswith(key + ":") for line in text.splitlines()):
                homes[key].append(path.relative_to(REPO_CONFIG).as_posix())
    assert homes == {key: [PARSING_FILE] for key in homes}

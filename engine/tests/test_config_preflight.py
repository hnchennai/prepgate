# SPDX-License-Identifier: Apache-2.0
"""Fix slice "config preflight": every config file a run reads is checked before it starts.

Some config was parsed late: the readiness files in `score`, the regulatory mapping and
the cover credit in `pack`, which runs after `raw_file`. A file off its shape then failed
Apply after a `delete` retention had removed the raw file, or the failure path removed it
(spec scenario 10). The person had to fix the config and had no input left.

Now `run` parses every config file first, in Inspect and in Apply. A bad file stops the
run before any step: no lineage line, no export, no pack, no deletion. A valid config
gives the same bundle, byte for byte, as before. Made-up data only.
"""

import json
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from apply_helpers import WORKSPACE, set_key, write_tape
from canary.sentinels import CANARY_FIXTURE
from helpers import REPO_CONFIG, config_with
from prepgate_engine import cli, lineage
from prepgate_engine.checks import validate_catalogue
from prepgate_engine.config import LoadedConfig, load_config
from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.logging_setup import setup_logging
from prepgate_engine.pack.library import load_weasyprint
from prepgate_engine.settings import IngestSettings, load_ingest_settings

BRANDING = "pack/branding.yaml"
MAPPING = "regulatory/rbi-dg-draft-2026-07.yaml"
CREDIT_MODEL = "readiness/credit_model.yaml"
# A made-up credit. It must never be printed, whatever happens to the file.
MARKER = "Asha"

# Each case: its id, the file broken, and how. `None` as the old text means the file is
# written whole with the new text.
LATE = [
    ("branding", BRANDING, None, f"version: 1\ncredit: {MARKER} Verma\nnote: {MARKER}\n"),
    ("regulatory", MAPPING, "coverage: partial", "coverage: sometimes"),
    ("readiness", CREDIT_MODEL, "STR-001: {weight: 1}", "XXX-999: {weight: 1}"),
]
# Read by Inspect's own steps or by Apply before its pipeline: checked before as well,
# now all at the start. `ingest` was checked at the start before this slice too: it is
# the control for what a config refusal of Inspect leaves (nothing).
EARLY = [
    ("ingest", "ingest/ingest.yaml", "max_columns: 1000", "max_columns: lots"),
    ("masking", "pii/masking.yaml", "mixed_action: redact", "mixed_action: shrug"),
    ("retention", "retention/raw_file.yaml", "retention: keep", "retention: sometimes"),
    ("profile", "profile/profile.yaml", "min_group_size: 10", "min_group_size: ten"),
    (
        "clearable-roles",
        "pii/recognisers.yaml",
        "clearable_roles: [sanctioned_amount,",
        "clearable_roles: [customer_id, sanctioned_amount,",
    ),
    ("parsing", "parsing/parsing.yaml", "type_share_min: 0.95", "type_share_min: most"),
    # Slice 3b-1: Inspect's `residual_preview` step runs Apply's safe fixes on a copy.
    ("safe-fixes", "standardise/safe_fixes.yaml", "trim: true", "trim: sometimes"),
]


@pytest.fixture(autouse=True)
def _key(monkeypatch: pytest.MonkeyPatch) -> None:
    set_key(monkeypatch)


def broken_config(parent: Path, path: str, old: str | None, new: str) -> Path:
    if old is None:
        folder = config_with(parent, {})
        (folder / path).write_text(new, encoding="utf-8")
        return folder
    return config_with(parent, {path: [(old, new)]})


def break_in_place(folder: Path, path: str, old: str | None, new: str) -> None:
    target = folder / path
    if old is None:
        target.write_text(new, encoding="utf-8")
        return
    text = target.read_text(encoding="utf-8")
    assert old in text
    target.write_text(text.replace(old, new, 1), encoding="utf-8")


def upload(tmp_path: Path) -> Path:
    return write_tape(tmp_path / "in", CANARY_FIXTURE.read_text(encoding="utf-8"), "canary.csv")


def run_args(source: Path, out: Path, config: Path, phase: str, *extra: str) -> list[str]:
    arguments = [
        "run",
        *("--input", str(source), "--out", str(out), "--config", str(config)),
        *("--phase", phase, "--workspace", WORKSPACE),
    ]
    if phase == "inspect":
        arguments += ["--as-of", "2026-10-31"]
    return [*arguments, *extra]


def snapshot(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def checked_before_this_fix(config: LoadedConfig) -> IngestSettings:
    """What `run` checked up front before this slice: ingest settings and the catalogue.
    Stands in for the preflight to make a bundle as the engine before it would."""
    settings = load_ingest_settings(config)
    validate_catalogue(config)
    return settings


def refused_file(err: str) -> str | None:
    """The config file the refusal's log line names, if any."""
    for line in err.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("event") == "config_refused":
            return record.get("config_file")
    return None


# --- criterion 2 (a): Inspect refuses a bad config file and writes nothing ---


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [case[1:] for case in LATE + EARLY],
    ids=[case[0] for case in LATE + EARLY],
)
def test_inspect_refuses_a_bad_config_file_before_anything_is_written(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], path: str, old: str | None, new: str
) -> None:
    """As a refused config of ingest always did (the control case): the output folder is
    not made, the input is untouched, the log names the file and
    the error names the code. Nothing of the file's text is printed."""
    config = broken_config(tmp_path, path, old, new)
    source, out = upload(tmp_path), tmp_path / "out"
    capfd.readouterr()
    code = cli.main(run_args(source, out, config, "inspect"))
    stdout, err = capfd.readouterr()
    assert code == 1
    assert "[CONFIG_VALUE_INVALID]" in err.splitlines()[-1]
    assert refused_file(err) == path
    assert not out.exists(), "nothing is written, not even a lineage line"
    assert source.read_bytes() == CANARY_FIXTURE.read_bytes()
    for text in (MARKER, "sometimes", "shrug", "lots", "most", "XXX-999"):
        assert text not in stdout + err


# --- criterion 2 (b): Apply with `delete` keeps the raw file when a config file is bad ---


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [case[1:] for case in LATE],
    ids=[case[0] for case in LATE],
)
def test_apply_with_delete_keeps_the_raw_file_when_a_late_config_file_is_bad(
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    old: str | None,
    new: str,
) -> None:
    """The bundle was made by an Inspect that did not check these files (the engine before
    this slice). Apply with `delete` must refuse before any step, so the raw file stays
    byte for byte and the bundle is as Inspect left it."""
    config = broken_config(tmp_path, path, old, new)
    source, out = upload(tmp_path), tmp_path / "out"
    with monkeypatch.context() as patch:
        patch.setattr(cli, "preflight_config", checked_before_this_fix, raising=False)
        assert cli.main(run_args(source, out, config, "inspect")) == 0
    before = snapshot(out)
    capfd.readouterr()
    code = cli.main(run_args(source, out, config, "apply", "--raw-retention", "delete"))
    stdout, err = capfd.readouterr()
    assert code == 1
    assert "[CONFIG_VALUE_INVALID]" in err.splitlines()[-1]
    assert refused_file(err) == path
    assert source.exists(), "the person fixes the config and runs again: the input is there"
    assert source.read_bytes() == CANARY_FIXTURE.read_bytes()
    assert snapshot(out) == before, "no lineage event, no export, no pack"
    assert MARKER not in stdout + err and "sometimes" not in stdout + err


def test_apply_with_delete_keeps_the_raw_file_when_the_retention_file_says_delete(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same with `delete` set in config, not by the flag."""
    config = broken_config(tmp_path, BRANDING, None, LATE[0][3])
    break_in_place(config, "retention/raw_file.yaml", "retention: keep", "retention: delete")
    source, out = upload(tmp_path), tmp_path / "out"
    with monkeypatch.context() as patch:
        patch.setattr(cli, "preflight_config", checked_before_this_fix, raising=False)
        assert cli.main(run_args(source, out, config, "inspect")) == 0
    before = snapshot(out)
    capfd.readouterr()
    assert cli.main(run_args(source, out, config, "apply")) == 1
    err = capfd.readouterr().err
    assert "[CONFIG_VALUE_INVALID]" in err.splitlines()[-1]
    assert refused_file(err) == BRANDING
    assert source.read_bytes() == CANARY_FIXTURE.read_bytes()
    assert snapshot(out) == before


# Valid at Inspect, broken before Apply: safe fixes is read by both phases from slice
# 3b-1 on, and this case still holds for it (3b-1 fix round 1, item 12).
BETWEEN = [*LATE, next(case for case in EARLY if case[0] == "safe-fixes")]


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [case[1:] for case in BETWEEN],
    ids=[case[0] for case in BETWEEN],
)
def test_a_file_made_bad_between_inspect_and_apply_is_refused_and_deletes_nothing(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], path: str, old: str | None, new: str
) -> None:
    """Valid at Inspect, off its shape at Apply. Apply refuses before any step. The
    preflight runs before the check that the config is Inspect's, so the refusal names
    the bad file."""
    config = config_with(tmp_path, {})
    source, out = upload(tmp_path), tmp_path / "out"
    assert cli.main(run_args(source, out, config, "inspect")) == 0
    before = snapshot(out)
    break_in_place(config, path, old, new)
    capfd.readouterr()
    code = cli.main(run_args(source, out, config, "apply", "--raw-retention", "delete"))
    err = capfd.readouterr().err
    assert code == 1
    assert "[CONFIG_VALUE_INVALID]" in err.splitlines()[-1]
    assert refused_file(err) == path
    assert source.read_bytes() == CANARY_FIXTURE.read_bytes()
    assert snapshot(out) == before


# --- criterion 1: one function checks it all ---


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [case[1:] for case in LATE + EARLY],
    ids=[case[0] for case in LATE + EARLY],
)
def test_preflight_refuses_each_bad_file_with_the_loaders_code(
    tmp_path: Path, path: str, old: str | None, new: str
) -> None:
    from prepgate_engine.preflight import preflight_config

    config = load_config(broken_config(tmp_path, path, old, new))
    with pytest.raises(EngineError) as caught:
        preflight_config(config)
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_preflight_checks_every_readiness_file_not_only_the_chosen_ones(tmp_path: Path) -> None:
    from prepgate_engine.preflight import preflight_config

    folder = config_with(tmp_path, {})
    (folder / "readiness/rag_llm.yaml").write_text("version: 1\n", encoding="utf-8")
    with pytest.raises(EngineError) as caught:
        preflight_config(load_config(folder))
    assert caught.value.code is ErrorCode.CONFIG_VALUE_INVALID


def test_preflight_on_a_valid_config_returns_the_ingest_settings_and_logs_nothing(
    capfd: pytest.CaptureFixture[str],
) -> None:
    from prepgate_engine.preflight import preflight_config

    config = load_config(REPO_CONFIG)
    setup_logging()
    capfd.readouterr()
    assert preflight_config(config) == load_ingest_settings(config)
    assert capfd.readouterr() == ("", "")


def test_run_calls_the_preflight_and_no_longer_checks_piecemeal() -> None:
    """`_run` calls one thing. The `pack --bundle` and `score --bundle` commands keep
    their own loading: they read a finished bundle and no raw file."""
    source = Path(cli.__file__).read_text(encoding="utf-8")
    body = source[source.index("def _run(") : source.index("def _sheets(")]
    assert body.count("preflight_config(config)") == 1
    assert "validate_catalogue(" not in body


# --- criterion 3: a valid config behaves exactly as before ---


class _FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return datetime(2026, 11, 2, 9, 30, tzinfo=UTC)


def test_a_valid_config_gives_the_same_bundle_byte_for_byte_and_the_same_logs(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One run with the preflight, one with only the checks made before this slice. With
    the clock and the run id fixed, every file of both bundles is the same bytes: profile,
    findings, columns, export, dataset, scores, lineage, manifest and the pack. The logs
    are the same lines: the preflight writes no lineage event and no log line."""
    # The PDF library warns once, when it loads, on a machine without HarfBuzz-Subset. Loaded
    # here, so that the line is not in the first run's logs only.
    load_weasyprint()
    monkeypatch.setattr(lineage, "datetime", _FixedClock)
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=7))
    source = upload(tmp_path)

    def both_phases(out: Path) -> list[dict]:
        capfd.readouterr()
        assert cli.main(run_args(source, out, REPO_CONFIG, "inspect")) == 0
        assert cli.main(run_args(source, out, REPO_CONFIG, "apply")) == 0
        records = [json.loads(line) for line in capfd.readouterr().err.splitlines()]
        for record in records:
            record.pop("ts", None)
        return records

    with_preflight = both_phases(tmp_path / "now")
    with monkeypatch.context() as patch:
        patch.setattr(cli, "preflight_config", checked_before_this_fix, raising=False)
        before_it = both_phases(tmp_path / "before")
    now, then = snapshot(tmp_path / "now"), snapshot(tmp_path / "before")
    assert "evidence_pack.pdf" in now and "masked.csv" in now
    assert sorted(now) == sorted(then)
    assert [name for name in now if now[name] != then[name]] == []
    assert with_preflight == before_it


def test_the_pack_command_still_draws_a_finished_bundle(
    tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    source, out = upload(tmp_path), tmp_path / "out"
    assert cli.main(run_args(source, out, REPO_CONFIG, "inspect")) == 0
    assert cli.main(run_args(source, out, REPO_CONFIG, "apply")) == 0
    target = tmp_path / "again.pdf"
    capfd.readouterr()
    code = cli.main(
        ["pack", "--bundle", str(out), "--config", str(REPO_CONFIG), "--out", str(target)]
    )
    assert code == 0, capfd.readouterr().err
    assert target.read_bytes() == (out / "evidence_pack.pdf").read_bytes()
    shutil.rmtree(out)

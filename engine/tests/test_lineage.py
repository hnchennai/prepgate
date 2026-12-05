# SPDX-License-Identifier: Apache-2.0
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from prepgate_engine import __version__
from prepgate_engine.errors import EngineError
from prepgate_engine.lineage import GENESIS_HASH, LineageWriter, verify_chain

EVENT_KEYS = {
    "seq",
    "timestamp",
    "run_id",
    "step",
    "column",
    "operation",
    "parameters",
    "rows_affected",
    "engine_version",
    "config_hashes",
    "prev_hash",
    "hash",
}


def make_chain(path: Path, events: int = 5) -> LineageWriter:
    writer = LineageWriter(path, run_id="run-test", config_hashes={"checks/a.yaml": "ab" * 32})
    for index in range(events):
        writer.emit(
            step="standardise",
            column=f"col_{index}",
            operation="trim",
            parameters={"mode": "both", "limit": index},
            rows_affected=index,
        )
    return writer


def read_lines(path: Path) -> list[str]:
    return path.read_text().splitlines()


def write_lines(path: Path, lines: list[str]) -> None:
    path.write_text("".join(line + "\n" for line in lines))


def test_event_has_every_field_and_chains_from_genesis(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path, events=2)
    first, second = (json.loads(line) for line in read_lines(path))

    assert set(first) == EVENT_KEYS
    assert first["seq"] == 0
    assert first["prev_hash"] == GENESIS_HASH
    assert first["run_id"] == "run-test"
    assert first["step"] == "standardise"
    assert first["column"] == "col_0"
    assert first["operation"] == "trim"
    assert first["parameters"] == {"mode": "both", "limit": 0}
    assert first["engine_version"] == __version__
    assert first["config_hashes"] == {"checks/a.yaml": "ab" * 32}
    assert datetime.fromisoformat(first["timestamp"]).utcoffset() == UTC.utcoffset(None)
    assert second["seq"] == 1
    assert second["prev_hash"] == first["hash"]


def test_intact_chain_verifies(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    report = verify_chain(path)
    assert report.ok
    assert report.events == 5
    assert report.broken_line is None


def test_column_may_be_null(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    writer = LineageWriter(path, run_id="run-test", config_hashes={})
    writer.emit(step="ingest", operation="raw_file_registered")
    assert json.loads(read_lines(path)[0])["column"] is None
    assert verify_chain(path).ok


@pytest.mark.parametrize("line_index", range(5))
def test_edited_line_is_reported(tmp_path: Path, line_index: int) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)
    event = json.loads(lines[line_index])
    event["rows_affected"] += 1
    lines[line_index] = json.dumps(event, sort_keys=True, separators=(",", ":"))
    write_lines(path, lines)

    report = verify_chain(path)
    assert not report.ok
    assert report.broken_line == line_index + 1
    assert report.reason == "hash_mismatch"


@pytest.mark.parametrize("line_index", range(4))
def test_deleted_line_is_reported(tmp_path: Path, line_index: int) -> None:
    # The last line is covered by the manifest anchor, see test_manifest.py.
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)
    del lines[line_index]
    write_lines(path, lines)

    report = verify_chain(path)
    assert not report.ok
    assert report.broken_line == line_index + 1


@pytest.mark.parametrize("line_index", range(4))
def test_reordered_lines_are_reported(tmp_path: Path, line_index: int) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)
    lines[line_index], lines[line_index + 1] = lines[line_index + 1], lines[line_index]
    write_lines(path, lines)

    report = verify_chain(path)
    assert not report.ok
    assert report.broken_line == line_index + 1


@pytest.mark.parametrize("line_index", range(6))
def test_inserted_copy_is_reported(tmp_path: Path, line_index: int) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)
    lines.insert(line_index, lines[2])
    write_lines(path, lines)

    report = verify_chain(path)
    assert not report.ok
    # A copy of line 3 put back at index 2 leaves line 3 valid. The break is the next line.
    assert report.broken_line == (4 if line_index == 2 else line_index + 1)


@pytest.mark.parametrize("line_index", range(5))
def test_inserted_forged_line_is_reported(tmp_path: Path, line_index: int) -> None:
    """A forged line with a valid hash of its own still breaks the line after it."""
    from prepgate_engine.lineage import event_hash

    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)
    forged = json.loads(lines[line_index])
    forged["operation"] = "forged"
    del forged["hash"]
    forged["hash"] = event_hash(forged)
    lines.insert(line_index, json.dumps(forged, sort_keys=True, separators=(",", ":")))
    write_lines(path, lines)

    report = verify_chain(path)
    assert not report.ok
    assert report.broken_line == line_index + 2


def test_garbage_and_blank_lines_are_reported(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)
    write_lines(path, [lines[0], "not json", *lines[1:]])
    assert verify_chain(path).broken_line == 2
    assert verify_chain(path).reason == "not_json"

    write_lines(path, [lines[0], "", *lines[1:]])
    assert verify_chain(path).broken_line == 2

    write_lines(path, [lines[0], '{"seq": 1}', *lines[2:]])
    assert verify_chain(path).reason == "wrong_fields"


def test_report_never_carries_line_content(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)
    write_lines(path, [lines[0], "MARKER-TEXT-IN-A-BAD-LINE", *lines[1:]])
    assert "MARKER-TEXT" not in repr(verify_chain(path))


def test_writer_resumes_an_existing_chain(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path, events=2)
    again = LineageWriter(path, run_id="run-test", config_hashes={})
    event = again.emit(step="mask", column="pan", operation="tokenise", rows_affected=3)
    assert event["seq"] == 2
    assert verify_chain(path).ok
    assert verify_chain(path).events == 3


def test_writer_refuses_to_extend_a_broken_chain(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path, events=3)
    lines = read_lines(path)
    write_lines(path, [lines[0], lines[2]])
    with pytest.raises(EngineError) as caught:
        LineageWriter(path, run_id="run-test", config_hashes={})
    assert caught.value.code == "LINEAGE_CHAIN_BROKEN"


def test_writer_refuses_another_runs_chain(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path, events=1)
    with pytest.raises(EngineError) as caught:
        LineageWriter(path, run_id="some-other-run", config_hashes={})
    assert caught.value.code == "LINEAGE_RUN_MISMATCH"


@pytest.mark.parametrize(
    "value",
    [1, 1.5, True, None, "from-config", ["a", "b"], []],
    ids=["int", "float", "bool", "none", "str", "list_of_str", "empty_list"],
)
def test_allowed_parameter_types(tmp_path: Path, value: object) -> None:
    path = tmp_path / "lineage.jsonl"
    writer = LineageWriter(path, run_id="run-test", config_hashes={})
    writer.emit(step="s", operation="o", parameters={"p": value})
    assert json.loads(read_lines(path)[0])["parameters"] == {"p": value}


@pytest.mark.parametrize(
    "value",
    [
        {"nested": "dict"},
        [1, 2],
        ["a", 1],
        ("a", "b"),
        b"bytes",
        float("nan"),
        float("inf"),
        object(),
    ],
    ids=["dict", "list_of_int", "mixed_list", "tuple", "bytes", "nan", "inf", "object"],
)
def test_refused_parameter_types(tmp_path: Path, value: object) -> None:
    path = tmp_path / "lineage.jsonl"
    writer = LineageWriter(path, run_id="run-test", config_hashes={})
    with pytest.raises(EngineError) as caught:
        writer.emit(step="s", operation="o", parameters={"p": value})
    assert caught.value.code == "LINEAGE_PARAMETER_REFUSED"
    assert not path.exists() or path.read_text() == ""


def test_refused_parameter_error_does_not_echo_the_value(tmp_path: Path) -> None:
    writer = LineageWriter(tmp_path / "lineage.jsonl", run_id="run-test", config_hashes={})
    with pytest.raises(EngineError) as caught:
        writer.emit(step="s", operation="o", parameters={"p": {"cell": "SECRET-CELL-VALUE"}})
    assert "SECRET-CELL-VALUE" not in str(caught.value)
    assert "SECRET-CELL-VALUE" not in caught.value.message


def test_non_string_parameter_key_is_refused(tmp_path: Path) -> None:
    writer = LineageWriter(tmp_path / "lineage.jsonl", run_id="run-test", config_hashes={})
    with pytest.raises(EngineError):
        writer.emit(step="s", operation="o", parameters={1: "x"})  # type: ignore[dict-item]


def test_negative_rows_affected_is_refused(tmp_path: Path) -> None:
    writer = LineageWriter(tmp_path / "lineage.jsonl", run_id="run-test", config_hashes={})
    with pytest.raises(EngineError):
        writer.emit(step="s", operation="o", rows_affected=-1)


def test_nan_literal_and_bad_bytes_are_reported_not_raised(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = read_lines(path)

    write_lines(path, [lines[0].replace('"rows_affected":0', '"rows_affected":NaN'), *lines[1:]])
    report = verify_chain(path)
    assert (report.ok, report.broken_line) == (False, 1)

    path.write_bytes(lines[0].encode() + b"\n\xff\xfe\n" + lines[1].encode() + b"\n")
    report = verify_chain(path)
    assert (report.ok, report.broken_line) == (False, 2)


# --- F3: verifier gaps ---


def canonical(event: dict[str, object]) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":"))


def test_report_carries_the_head_hash_and_run_id(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    writer = make_chain(path, events=3)
    report = verify_chain(path)
    last = json.loads(read_lines(path)[-1])
    assert (report.head_hash, report.run_id, report.events) == (last["hash"], "run-test", 3)
    assert (writer.head_hash, writer.next_seq) == (last["hash"], 3)


@pytest.mark.parametrize("line_index", [0, 2, 4])
def test_line_that_parses_the_same_but_is_not_the_canonical_text_is_reported(
    tmp_path: Path, line_index: int
) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    original = read_lines(path)
    event = json.loads(original[line_index])

    variants = {
        "spaces": json.dumps(event, sort_keys=True),
        "duplicate_key": original[line_index][:-1] + f',"seq":{line_index}}}',
        "duplicate_key_first": '{"step":"forged",' + original[line_index][1:],
        "key_order": json.dumps(dict(reversed(sorted(event.items()))), separators=(",", ":")),
        "trailing_space": original[line_index] + " ",
        "carriage_return": original[line_index] + "\r",
    }
    for name, text in variants.items():
        assert json.loads(text) == event, name
        lines = list(original)
        lines[line_index] = text
        write_lines(path, lines)
        report = verify_chain(path)
        assert (report.ok, report.broken_line, report.reason) == (
            False,
            line_index + 1,
            "not_canonical",
        ), name


def test_bad_byte_is_a_broken_line_not_a_replaced_character(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    lines = [line.encode() for line in read_lines(path)]
    lines[3] = lines[3].replace(b'"trim"', b'"tr\xffm"')
    path.write_bytes(b"".join(line + b"\n" for line in lines))
    report = verify_chain(path)
    assert (report.ok, report.broken_line, report.reason) == (False, 4, "not_utf8")


def test_mixed_run_ids_fail_even_when_every_hash_is_recomputed(tmp_path: Path) -> None:
    from prepgate_engine.lineage import event_hash

    path = tmp_path / "lineage.jsonl"
    make_chain(path)
    events = [json.loads(line) for line in read_lines(path)]
    prev = events[1]["hash"]
    for event in events[2:]:
        del event["hash"]
        event["run_id"] = "some-other-run"
        event["prev_hash"] = prev
        event["hash"] = prev = event_hash(event)
    write_lines(path, [canonical(event) for event in events])

    report = verify_chain(path)
    assert (report.ok, report.broken_line, report.reason) == (False, 3, "run_id_mismatch")


def test_partial_last_line_is_reported_and_refused_on_resume(tmp_path: Path) -> None:
    path = tmp_path / "lineage.jsonl"
    make_chain(path, events=3)
    whole = path.read_bytes()
    for cut in (whole[:-1], whole[:-40], whole + b'{"seq":3'):
        path.write_bytes(cut)
        report = verify_chain(path)
        assert (report.ok, report.reason) == (False, "partial_line")
        with pytest.raises(EngineError) as caught:
            LineageWriter(path, run_id="run-test", config_hashes={})
        assert caught.value.code == "LINEAGE_PARTIAL_LINE"
        assert path.read_bytes() == cut, "the writer does not repair the file"


def test_every_append_is_synced_to_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    synced: list[int] = []
    real_fsync = os.fsync
    monkeypatch.setattr(os, "fsync", lambda fd: (synced.append(fd), real_fsync(fd))[1])
    make_chain(tmp_path / "lineage.jsonl", events=3)
    assert len(synced) == 3


@pytest.mark.parametrize(
    ("parameters", "allowed"),
    [
        ({"k" * 64: 1}, True),
        ({"k" * 65: 1}, False),
        ({"": 1}, False),
        ({"p": "v" * 256}, True),
        ({"p": "v" * 257}, False),
        ({"p": ["v"] * 64}, True),
        ({"p": ["v"] * 65}, False),
        ({"p": ["v" * 257]}, False),
        ({"p": "lone \ud800 surrogate"}, False),
        ({"p": ["ok", "lone \udfff"]}, False),
        ({"key\ud800": 1}, False),
        ({"p": "line\nbreak"}, False),
        ({"p": "nul\x00"}, False),
        ({"p": "delete\x7f"}, False),
        ({"p": "c1 control \x85"}, False),
        ({"key\t": 1}, False),
        ({"p": "accents and scripts are fine: é அ"}, True),
    ],
)
def test_parameter_caps_and_characters(
    tmp_path: Path, parameters: dict[str, object], allowed: bool
) -> None:
    path = tmp_path / "lineage.jsonl"
    writer = LineageWriter(path, run_id="run-test", config_hashes={})
    if allowed:
        writer.emit(step="s", operation="o", parameters=parameters)  # type: ignore[arg-type]
        assert verify_chain(path).ok
    else:
        with pytest.raises(EngineError) as caught:
            writer.emit(step="s", operation="o", parameters=parameters)  # type: ignore[arg-type]
        assert caught.value.code == "LINEAGE_PARAMETER_REFUSED"
        assert not path.exists() or path.read_text() == ""


@pytest.mark.parametrize(
    ("fields", "allowed"),
    [
        ({"column": "c" * 256}, True),
        ({"column": "c" * 257}, False),
        ({"column": "tab\tin name"}, False),
        ({"column": "lone \ud800"}, False),
        ({"column": ""}, True),
        ({"step": "s" * 65}, False),
        ({"step": "bad\nstep"}, False),
        ({"operation": "o" * 65}, False),
        ({"operation": "bad\x00"}, False),
    ],
)
def test_column_step_and_operation_caps(
    tmp_path: Path, fields: dict[str, str], allowed: bool
) -> None:
    path = tmp_path / "lineage.jsonl"
    writer = LineageWriter(path, run_id="run-test", config_hashes={})
    arguments = {"step": "s", "operation": "o", **fields}
    if allowed:
        writer.emit(**arguments)  # type: ignore[arg-type]
        assert verify_chain(path).ok
    else:
        with pytest.raises(EngineError) as caught:
            writer.emit(**arguments)  # type: ignore[arg-type]
        assert caught.value.code == "LINEAGE_EVENT_INVALID"
        assert not path.exists() or path.read_text() == ""

# SPDX-License-Identifier: Apache-2.0
import io
import json
import logging
import warnings

import pytest

from prepgate_engine.errors import EngineError, ErrorCode
from prepgate_engine.logging_setup import LOGGER_NAME, LogEvent, log_event, setup_logging

# Shaped like a PAN: letters and digits only, so it would pass a token pattern.
S = "ZZZPZ9999Z"
S_FREE = "Zebediah Quixote-Canary <canary.sentinel@example.invalid>"


@pytest.fixture
def stream() -> io.StringIO:
    buffer = io.StringIO()
    setup_logging(stream=buffer)
    return buffer


def lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_log_event_writes_one_json_line(stream: io.StringIO) -> None:
    log_event(LogEvent.STEP_STARTED, step="ingest", run_id="abc123", rows=3, share=0.5, ok=True)
    (entry,) = lines(stream)
    assert entry == {
        "event": "step_started",
        "level": "INFO",
        "ok": True,
        "rows": 3,
        "run_id": "abc123",
        "share": 0.5,
        "step": "ingest",
        "ts": entry["ts"],
    }


# --- F2: every reproduced way of getting free text into a log line ---


def test_fstring_through_the_engine_logger_is_dropped(stream: io.StringIO) -> None:
    logging.getLogger(LOGGER_NAME).info(f"x {S}")
    logging.getLogger(LOGGER_NAME + ".steps").error(f"x {S_FREE}")
    assert S not in stream.getvalue() and S_FREE not in stream.getvalue()
    assert [entry["event"] for entry in lines(stream)] == ["foreign_log", "foreign_log"]


@pytest.mark.parametrize("event", [S, "step_started", "made_up_event", None, 7])
def test_log_event_refuses_anything_but_a_log_event(stream: io.StringIO, event: object) -> None:
    with pytest.raises(EngineError) as caught:
        log_event(event)  # type: ignore[arg-type]
    assert caught.value.code is ErrorCode.LOG_EVENT_REFUSED
    assert stream.getvalue() == ""


def test_forged_extra_fields_are_dropped(stream: io.StringIO) -> None:
    logger = logging.getLogger(LOGGER_NAME)
    logger.info("step_started", extra={"fields": {"v": S}})
    logger.info("step_started", extra={"fields": {"step": S}})
    logger.info(LogEvent.STEP_STARTED, extra={"prepgate_event": {"step": S}})
    assert S not in stream.getvalue()
    assert {entry["event"] for entry in lines(stream)} == {"foreign_log"}


@pytest.mark.parametrize(
    "fields",
    [
        {"pan": S},
        {"column": "customer_name"},
        {"detail": S_FREE},
        {"step": S_FREE},
        {"step": "a" * 129},
        {"step": ""},
        {"code": "line one\nline two"},
        {"rows": [1, 2]},
        {"rows": {"a": 1}},
        {"share": float("nan")},
        {"share": float("inf")},
        {"Rows": 1},
        {S: 1},
        {"a" * 33: 1},
    ],
    ids=[
        "str_under_free_key",
        "column_name",
        "free_text",
        "free_text_under_allowed_key",
        "too_long",
        "empty",
        "newline",
        "list",
        "dict",
        "nan",
        "inf",
        "key_not_snake_case",
        "key_is_a_value",
        "key_too_long",
    ],
)
def test_log_event_refuses_fields_that_could_carry_data(
    stream: io.StringIO, fields: dict[str, object]
) -> None:
    with pytest.raises(EngineError) as caught:
        log_event(LogEvent.STEP_STARTED, **fields)  # type: ignore[arg-type]
    assert caught.value.code is ErrorCode.LOG_FIELD_REFUSED
    assert stream.getvalue() == ""


@pytest.mark.parametrize(
    "key", ["step", "phase", "code", "exc_type", "run_id", "check_id", "config_file"]
)
def test_allow_listed_keys_take_a_token(stream: io.StringIO, key: str) -> None:
    log_event(LogEvent.STEP_STARTED, **{key: "checks/sample_checks.yaml"})
    assert lines(stream)[0][key] == "checks/sample_checks.yaml"


@pytest.mark.parametrize("word", ["expired", "job_running", "applied", "busy"])
def test_why_a_review_cannot_change_logs_one_of_four_words(stream: io.StringIO, word: str) -> None:
    # Slice 3b-1 fix round 2, item 2: the key says what it is, and its value is fixed.
    log_event(LogEvent.REVIEW_REFUSED, not_editable_because=word)
    assert lines(stream)[0]["not_editable_because"] == word


@pytest.mark.parametrize(
    "fields",
    [
        {"not_editable_because": "refused"},
        {"not_editable_because": "loan_id"},
        {"reason": "applied"},
        {"not_editable_because": ["busy"]},
    ],
)
def test_why_a_review_cannot_change_takes_nothing_else(
    stream: io.StringIO, fields: dict[str, object]
) -> None:
    with pytest.raises(EngineError) as caught:
        log_event(LogEvent.REVIEW_REFUSED, **fields)  # type: ignore[arg-type]
    assert caught.value.code is ErrorCode.LOG_FIELD_REFUSED
    assert stream.getvalue() == ""


def test_the_four_words_are_the_servers_four() -> None:
    from prepgate_engine.logging_setup import NOT_EDITABLE_WORDS
    from prepgate_engine.serve import _SAVE_REFUSED

    assert frozenset(_SAVE_REFUSED) == NOT_EDITABLE_WORDS


def test_columns_are_logged_by_position(stream: io.StringIO) -> None:
    log_event(LogEvent.STEP_STARTED, step="mask", column_index=4)
    assert lines(stream)[0]["column_index"] == 4


def test_exception_text_and_traceback_are_never_rendered(stream: io.StringIO) -> None:
    logger = logging.getLogger(LOGGER_NAME)
    try:
        raise ValueError(S_FREE)
    except ValueError:
        logger.exception("step_failed")
        logger.error("step_failed", exc_info=True, stack_info=True)
    output = stream.getvalue()
    assert S_FREE not in output
    assert "Traceback" not in output
    assert [entry["exc_type"] for entry in lines(stream)] == ["ValueError", "ValueError"]


def test_other_libraries_log_without_their_message(stream: io.StringIO) -> None:
    logging.getLogger("some_data.library").warning("bad cell %s", S)
    logging.getLogger("some_data.library").error(f"bad cell {S}")
    assert S not in stream.getvalue()
    assert lines(stream) == [
        {"event": "foreign_log", "level": level, "logger": "some_data.library", "ts": entry["ts"]}
        for level, entry in zip(("WARNING", "ERROR"), lines(stream), strict=True)
    ]


@pytest.mark.parametrize("name", [S_FREE, "bad name", "9000000001", "a..b", "x" * 200, "né"])
def test_logger_name_that_is_not_a_dotted_identifier_is_not_printed(
    stream: io.StringIO, name: str
) -> None:
    logging.getLogger(name).error("anything")
    assert name not in stream.getvalue()
    assert "logger" not in lines(stream)[0]


def test_custom_level_names_are_not_printed(stream: io.StringIO) -> None:
    logging.addLevelName(45, S)
    try:
        logging.getLogger("some_library").log(45, "anything")
    finally:
        logging.addLevelName(45, "Level 45")
    assert S not in stream.getvalue()
    assert lines(stream)[0]["level"] == "45"


def test_warnings_log_their_category_and_line_only(stream: io.StringIO) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("always")
        setup_logging(stream=stream)
        warnings.warn(f"could not parse {S}", UserWarning, stacklevel=1)
    assert S not in stream.getvalue()
    entry = lines(stream)[-1]
    assert (entry["event"], entry["exc_type"]) == ("warning", "UserWarning")
    assert isinstance(entry["line"], int)


def test_setup_twice_does_not_duplicate_lines(stream: io.StringIO) -> None:
    setup_logging(stream=stream)
    log_event(LogEvent.STEP_STARTED)
    assert len(lines(stream)) == 1

# SPDX-License-Identifier: Apache-2.0
import pytest

from prepgate_engine.errors import MESSAGES, EngineError, ErrorCode, LineageViolation, StepFailed

S = "ZZZPZ9999Z"


def test_every_code_has_one_fixed_message() -> None:
    assert set(MESSAGES) == set(ErrorCode)
    assert all(text and text == text.strip() for text in MESSAGES.values())


def test_message_comes_from_the_catalogue() -> None:
    error = EngineError(ErrorCode.INPUT_NOT_FOUND)
    assert error.code is ErrorCode.INPUT_NOT_FOUND
    assert error.message == MESSAGES[ErrorCode.INPUT_NOT_FOUND]
    assert str(error) == f"INPUT_NOT_FOUND: {error.message}"


# --- F2: a caller cannot pass message text ---


def test_message_text_cannot_be_passed() -> None:
    with pytest.raises(TypeError) as caught:
        EngineError("X", f"bad {S}")  # type: ignore[call-arg, arg-type]
    assert S not in str(caught.value)
    with pytest.raises(TypeError) as caught:
        EngineError(ErrorCode.INPUT_NOT_FOUND, message=f"bad {S}")  # type: ignore[arg-type]
    assert S not in str(caught.value)


@pytest.mark.parametrize("code", [S, "INPUT_NOT_FOUND", "MADE_UP", None])
def test_code_must_be_an_error_code(code: object) -> None:
    with pytest.raises(TypeError) as caught:
        EngineError(code)  # type: ignore[arg-type]
    assert S not in str(caught.value)


@pytest.mark.parametrize("value", [S, 1.5, True, None, [1]])
def test_params_are_ints_only(value: object) -> None:
    with pytest.raises(TypeError) as caught:
        EngineError(ErrorCode.LINEAGE_VIOLATION, columns=value)  # type: ignore[arg-type]
    assert S not in str(caught.value)


def test_int_params_fill_the_catalogue_text() -> None:
    error = LineageViolation("standardise", ("a", "b"))
    assert error.params == {"columns": 2}
    assert "2 column" in error.message
    assert (error.step, error.columns) == ("standardise", ("a", "b"))


def test_step_failed_keeps_a_class_name_only_if_it_looks_like_one() -> None:
    assert StepFailed("check", ValueError).exc_type == "ValueError"
    weird = type(f"bad {S}", (Exception,), {})
    assert StepFailed("check", weird).exc_type == "UnknownError"
    assert StepFailed("check", KeyboardInterrupt).code is ErrorCode.INTERRUPTED
    assert StepFailed("check", ValueError).code is ErrorCode.UNEXPECTED_ERROR

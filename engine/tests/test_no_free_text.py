# SPDX-License-Identifier: Apache-2.0
"""F2 guard rail: log calls and engine errors take no built-up text.

In `engine/src`, an argument to `log_event`, to `EngineError` and its subclasses, or
to any `logging` call must not be an f-string, a `%` format, a `.format()` call or a
`+` join. And only `logging_setup.py` may call a logger at all.
This is a static check. It reads the source, it does not run it.

It is a tripwire, not a wall. It catches formatting written directly inside the call.
It does not catch text built on an earlier line and passed in as a name, an alias of
`log_event`, or `str(cell)` as an argument. The real guard is at run time: `log_event`
takes only a `LogEvent` and checked fields, and `EngineError` takes only an `ErrorCode`
and whole numbers.
"""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src"
LOGGER_METHODS = {
    "debug",
    "info",
    "warning",
    "warn",
    "error",
    "critical",
    "fatal",
    "exception",
    "log",
    "getLogger",
}
GUARDED_NAMES = {"log_event", "EngineError", "LineageViolation", "StepFailed"}


def _built_text(node: ast.AST) -> bool:
    for inner in ast.walk(node):
        if isinstance(inner, ast.JoinedStr):
            return True
        if isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.Mod | ast.Add):
            return True
        if (
            isinstance(inner, ast.Call)
            and isinstance(inner.func, ast.Attribute)
            and inner.func.attr in {"format", "format_map", "join"}
        ):
            return True
    return False


def problems_in(source: str, *, logging_module: bool = False) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        is_logger_call = isinstance(func, ast.Attribute) and func.attr in LOGGER_METHODS
        is_guarded = isinstance(func, ast.Name) and func.id in GUARDED_NAMES
        if is_logger_call and not logging_module:
            found.append(f"line {node.lineno}: direct logger call")
        if (is_logger_call or is_guarded) and any(
            _built_text(argument) for argument in [*node.args, *(k.value for k in node.keywords)]
        ):
            found.append(f"line {node.lineno}: built-up text passed to a log or error call")
    return found


@pytest.mark.parametrize(
    "line",
    [
        'log_event(f"bad {cell}")',
        'log_event(LogEvent.STEP_STARTED, step=f"{cell}")',
        'log_event(LogEvent.STEP_STARTED, step="a" + cell)',
        'log_event(LogEvent.STEP_STARTED, step="%s" % cell)',
        'log_event(LogEvent.STEP_STARTED, step="{}".format(cell))',
        'log_event(LogEvent.STEP_STARTED, step=" ".join(cells))',
        'raise EngineError(f"bad {cell}")',
        'raise EngineError(ErrorCode.X, rows="bad " + cell)',
        'raise StepFailed(f"{cell}", ValueError)',
        'logger.info("plain text")',
        'logging.getLogger("x").warning("plain text")',
        'logging.error("plain text")',
        'log.debug("plain text")',
    ],
)
def test_bad_calls_are_flagged(line: str) -> None:
    assert problems_in(line)


@pytest.mark.parametrize(
    "line",
    [
        "log_event(LogEvent.STEP_STARTED, step=step.name, rows=count)",
        "raise EngineError(ErrorCode.INPUT_NOT_FOUND)",
        "raise LineageViolation(step.name, tuple(unnamed))",
        'text = f"{a} and {b}"',
    ],
)
def test_good_calls_pass(line: str) -> None:
    assert problems_in(line) == []


def test_logging_module_may_call_the_logger_but_not_build_text() -> None:
    assert problems_in('logging.getLogger(NAME).log(level, "x")', logging_module=True) == []
    assert problems_in('logging.getLogger(NAME).log(level, f"{x}")', logging_module=True)


def test_engine_source_passes() -> None:
    files = sorted(SRC.rglob("*.py"))
    assert len(files) >= 10, "the engine source was not found"
    problems = {
        str(path.relative_to(SRC)): found
        for path in files
        if (found := problems_in(path.read_text(), logging_module=path.name == "logging_setup.py"))
    }
    assert problems == {}

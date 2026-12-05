# SPDX-License-Identifier: Apache-2.0
"""Guard rail: engine code never reads the text of an exception it did not write.

Data libraries put cell values in their exception messages. So in `engine/src`:
- a caught exception may only be used as `type(exc)`, unless the handler catches
  `EngineError` alone, whose message is fixed text by contract;
- no `traceback` module, no `logger.exception`, no `exc_info` or `stack_info`,
  no `sys.exc_info()` and no `sys.exception()`.
This is a static check. It reads the source, it does not run it.
"""

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).parents[1] / "src"
BANNED_CALLS = {"exception", "exc_info", "print_exc", "format_exc"}
BANNED_KEYWORDS = {"exc_info", "stack_info"}


def problems_in(source: str) -> list[str]:
    tree = ast.parse(source)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    found: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            modules = [alias.name for alias in node.names] + [getattr(node, "module", None) or ""]
            if any(name.split(".")[0] == "traceback" for name in modules):
                found.append(f"line {node.lineno}: traceback module")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in BANNED_CALLS:
                found.append(f"line {node.lineno}: call to .{node.func.attr}()")
            if any(keyword.arg in BANNED_KEYWORDS for keyword in node.keywords):
                found.append(f"line {node.lineno}: exc_info or stack_info")
        elif isinstance(node, ast.ExceptHandler) and node.name:
            if isinstance(node.type, ast.Name) and node.type.id == "EngineError":
                continue
            for inner in ast.walk(node):
                if not (isinstance(inner, ast.Name) and inner.id == node.name):
                    continue
                parent = parents[inner]
                is_type_call = (
                    isinstance(parent, ast.Call)
                    and isinstance(parent.func, ast.Name)
                    and parent.func.id == "type"
                    and parent.args == [inner]
                )
                if not is_type_call:
                    found.append(f"line {inner.lineno}: caught exception used beyond type()")
    return found


@pytest.mark.parametrize(
    "body",
    [
        "except ValueError as e:\n    log(str(e))",
        'except ValueError as e:\n    log(f"bad {e}")',
        "except ValueError as e:\n    log(repr(e))",
        "except ValueError as e:\n    log(e.args)",
        'except ValueError as e:\n    raise EngineError("X", "bad " + str(e))',
        "except (EngineError, ValueError) as e:\n    keep = e",
        'except ValueError:\n    logger.exception("failed")',
        'except ValueError:\n    logger.error("failed", exc_info=True)',
        "except ValueError:\n    import traceback",
        "except ValueError:\n    from traceback import format_exc",
        "except ValueError:\n    sys.exc_info()",
    ],
)
def test_leaky_handlers_are_flagged(body: str) -> None:
    assert problems_in(f"try:\n    work()\n{body}\n")


@pytest.mark.parametrize(
    "body",
    [
        "except ValueError as e:\n    name = type(e).__name__",
        "except EngineError as e:\n    failure = e\n    log(e.code, e.message)",
        "except ValueError:\n    failed = True",
    ],
)
def test_safe_handlers_pass(body: str) -> None:
    assert problems_in(f"try:\n    work()\n{body}\n") == []


def test_engine_source_never_reads_exception_text() -> None:
    files = sorted(SRC.rglob("*.py"))
    assert len(files) >= 10, "the engine source was not found"
    problems = {
        str(path.relative_to(SRC)): found
        for path in files
        if (found := problems_in(path.read_text()))
    }
    assert problems == {}

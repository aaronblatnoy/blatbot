"""The package's own source, read and parsed once per test process.

Several tests walk every module of the package to hold a rule in place. Reading and parsing the whole package takes
seconds, and `ast.get_source_segment` splits the whole file into lines again on every call, so a walk over every
function of a long module took half a minute. Here a file is parsed once and its lines are split once.

The trees are shared: a test only reads them."""
from __future__ import annotations

import ast
from functools import lru_cache
from pathlib import Path
from typing import List, Tuple


@lru_cache(maxsize=None)
def _parsed(path: str, _mtime_ns: int) -> Tuple[str, ast.Module]:
    text = Path(path).read_text(encoding="utf-8")
    return text, ast.parse(text)


def parsed(path) -> Tuple[str, ast.Module]:
    """(text, tree) of a source file."""
    path = Path(path).resolve()
    return _parsed(str(path), path.stat().st_mtime_ns)


@lru_cache(maxsize=8)
def _lines(source: str) -> List[bytes]:
    # The parser's own line ends only: str.splitlines would also split at a form feed and others.
    return [line.encode("utf-8") for line in source.replace("\r\n", "\n").replace("\r", "\n").split("\n")]


def segment(source: str, node: ast.AST) -> str:
    """The source text of `node`, as ast.get_source_segment gives it."""
    lines = _lines(source)
    first, last = node.lineno - 1, node.end_lineno - 1
    if first == last:
        return lines[first][node.col_offset:node.end_col_offset].decode("utf-8")
    return b"\n".join([lines[first][node.col_offset:], *lines[first + 1:last],
                       lines[last][:node.end_col_offset]]).decode("utf-8")

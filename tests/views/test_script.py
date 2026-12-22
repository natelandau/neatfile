"""Tests for the lines scripts read."""

import os
import re
from pathlib import Path

import pytest

from neatfile.views.script import write_script_lines

ESCAPED_BYTES = {rb"\\": b"\\", rb"\t": b"\t", rb"\n": b"\n", rb"\r": b"\r"}


def _unescape(field: bytes) -> bytes:
    """Read a field the way a script does, and fail on an escape the README does not list."""
    return re.sub(rb"\\.?", lambda escape: ESCAPED_BYTES[escape[0]], field)


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(b"a\tb.txt", id="tab"),
        pytest.param(b"a\nb.txt", id="line-feed"),
        pytest.param(b"a\rb.txt", id="carriage-return"),
        pytest.param(b"a\\b.txt", id="backslash"),
        pytest.param(rb"a\tb.txt", id="backslash-before-t"),
        pytest.param(b"a\\\tb\\", id="backslash-before-tab-and-at-end"),
        pytest.param(b"note\xe9 \x1b[2J.txt", id="not-valid-text"),
    ],
)
@pytest.mark.skipif(os.name == "nt", reason="Windows names cannot hold these characters")
def test_script_line_gives_back_the_exact_paths(capfdbinary, name):
    """Verify each move is one line with one real tab, and unescaping it returns every byte."""
    paths = (Path("/old") / os.fsdecode(name), Path("/new") / os.fsdecode(name))

    write_script_lines([paths])

    output = capfdbinary.readouterr().out
    assert output.endswith(b"\n")
    fields = output.removesuffix(b"\n").split(b"\t")
    assert b"\n" not in output.removesuffix(b"\n")
    assert [_unescape(field) for field in fields] == [os.fsencode(path) for path in paths]


def test_script_line_keeps_windows_paths(capfdbinary, monkeypatch):
    """Verify a Windows path, where a backslash separates folders, prints as it is."""
    monkeypatch.setattr("neatfile.views.script.sys.platform", "win32")

    write_script_lines([(Path(r"C:\old\table.txt"), Path(r"C:\new\table.txt"))])

    assert capfdbinary.readouterr().out == b"C:\\old\\table.txt\tC:\\new\\table.txt\n"

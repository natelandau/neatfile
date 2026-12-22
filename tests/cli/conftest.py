"""Shared helpers for the CLI tests."""

import cappa
import pytest
from cappa.base import invoke

from neatfile.cli import NeatFile, configure_output
from neatfile.option_values import parse_command_line


def run_cli(argv: list[str]) -> int | str | None:
    """Invoke the CLI, which must end with an exit, and return its exit code.

    The arguments are read the way a real run reads them.
    """
    with pytest.raises(cappa.Exit) as exit_info:
        invoke(obj=NeatFile, argv=argv, backend=parse_command_line, deps=[configure_output])
    return exit_info.value.code


def without_whitespace(text: str) -> str:
    """Remove all whitespace so assertions survive Rich wrapping long lines.

    Captured output has `tmp_path` stripped by the `capsys_strip_tmp_path` setting.
    """
    return "".join(text.split())

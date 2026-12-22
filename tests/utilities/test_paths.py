"""Tests for path utilities."""

import pytest

from neatfile.utils.paths import shorten_home


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/home/ana", "~"),
        ("Cannot read '/home/ana/a b.txt': denied", "Cannot read '~/a b.txt': denied"),
        ("/home/ana/x and /home/ana/y", "~/x and ~/y"),
        ("/home/anabel/x", "/home/anabel/x"),
        ("/home/ana.old/x", "/home/ana.old/x"),
        ("/backup/home/ana/x", "/backup/home/ana/x"),
    ],
)
def test_shorten_home_only_changes_paths_under_home(text, expected, monkeypatch):
    """Verify only a path that starts with the whole home folder is shortened."""
    monkeypatch.setenv("HOME", "/home/ana")

    assert shorten_home(text) == expected

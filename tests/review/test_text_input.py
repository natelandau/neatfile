"""Tests for editing one line of text."""

import pytest

from neatfile.review import TextInput


@pytest.mark.parametrize(
    ("keys", "text", "cursor"),
    [
        (["x"], "axbc", 2),
        (["space", "é"], "a ébc", 3),
        (["backspace"], "bc", 0),
        (["backspace", "backspace"], "bc", 0),
        (["delete"], "ac", 1),
        (["end", "delete"], "abc", 3),
        (["home", "x"], "xabc", 1),
        (["end", "x"], "abcx", 4),
        (["left", "left", "x"], "xabc", 1),
        (["right", "right", "right", "x"], "abcx", 4),
    ],
)
def test_keys_edit_the_text(keys, text, cursor):
    """Verify each editing key changes the text at the cursor and is reported as used."""
    text_input = TextInput(text="abc", cursor=1)

    assert all(text_input.press(key) for key in keys)

    assert (text_input.text, text_input.cursor) == (text, cursor)


@pytest.mark.parametrize("key", ["up", "down", "enter", "escape", "interrupt"])
def test_other_keys_are_left_to_the_screen(key):
    """Verify a key that does not edit text is reported as unused and changes nothing."""
    text_input = TextInput(text="abc", cursor=1)

    assert not text_input.press(key)

    assert (text_input.text, text_input.cursor) == ("abc", 1)

"""Make text safe to print."""

import re

# Control characters, line and paragraph separators, bidirectional embeddings, overrides, and
# isolates, and the surrogates Python uses for bytes that are not valid UTF-8
_UNSAFE_CHARACTERS = re.compile(
    "[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]"
)
_REPLACEMENT_CHARACTER = "\N{REPLACEMENT CHARACTER}"


def display_text(name: str) -> str:
    """Replace the characters in a name that could change the terminal or fail to print.

    Call it on every filename, folder name, or error text before it reaches a terminal. Brackets
    and ordinary Unicode stay as they are.

    Args:
        name (str): The text to show.

    Returns:
        str: The text with each unsafe character replaced by U+FFFD.
    """
    return _UNSAFE_CHARACTERS.sub(_REPLACEMENT_CHARACTER, name)

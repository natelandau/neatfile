"""Stop every pytest run that could change the developer's own files.

pytest loads this file before any other, and before it imports a module of neatfile.
"""

import os
import sys
from pathlib import Path

import pytest
from scripts.run_protected import REAL_HOME, UNPROTECTED_TESTS_MESSAGE, find_writable_real_folder

# neatfile finds its folders during import, so this check must come first
_reachable_folder = REAL_HOME if Path.home().resolve() == REAL_HOME.resolve() else None
if sys.platform == "darwin" and not _reachable_folder:
    _open_folder = find_writable_real_folder(REAL_HOME, environ=os.environ)
    _reachable_folder = None if _open_folder is None else _open_folder.path
if _reachable_folder:
    pytest.exit(UNPROTECTED_TESTS_MESSAGE.format(folder=_reachable_folder), returncode=1)

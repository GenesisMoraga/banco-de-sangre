"""Repository locations, without importing Django.

Shared by the settings and by the test adapters, which run without Django or a database.
"""

from pathlib import Path
from typing import Final

# Django's BASE_DIR convention: the source directory, src/ (this file is src/config/paths.py).
BASE_DIR: Final = Path(__file__).resolve().parent.parent
# The original challenge files, read-only, at the repository root.
ORIGINAL_DATASET_DIR: Final = BASE_DIR.parent / "02_banco_sangre"

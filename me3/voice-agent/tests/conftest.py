"""Test path setup: shared helpers in tests/eval (e.g. doc_corpus) import by module name."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "eval"))

"""Scripts the server runs on other machines over SSH, and on the head itself for downloads.

Each one is standard-library Python and is copied as a plain file to the
machine that runs it, so none of them imports this package.
"""
from pathlib import Path

HELPERS = Path(__file__).resolve().parent

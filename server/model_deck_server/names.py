"""The names this server answers to.

Model Deck was published as Ownlight until December 2026, and Ownlight is now
the desktop app that connects to it. Released versions of that app ask for the
old names, so the old route, headers and settings are part of the interface.
"""
import os
from pathlib import Path

FOLDER = "model-deck"  # Beside the login folder on each machine: helpers and profiles, and under models/.
OLD_FOLDER = "ownlight"
MARKER = ".model-deck.json"  # Written into every verified download.
RESERVED_FILES = (MARKER, ".ownlight.json")
BRIDGES = ("/bridge/model-deck/", "/bridge/ownlight/")
MODELS = ("model-deck/models", "ownlight/models")
MACHINES = ("model-deck/machines", "ownlight/machines")
CLI = ("model-deck/cli", "ownlight/cli")


class NameConflict(ValueError):
    pass


def setting(name, environ=None, default=""):
    """MODEL_DECK_<name>, or the OWNLIGHT_<name> an earlier installation set. Two different values are refused: the
    desktop app reads the old name, and the server would answer to the new one."""
    environ = os.environ if environ is None else environ
    new, old = environ.get("MODEL_DECK_" + name), environ.get("OWNLIGHT_" + name)
    if new and old and new != old:
        raise NameConflict(f"MODEL_DECK_{name} and OWNLIGHT_{name} are both set and differ. Give them the same value, or remove OWNLIGHT_{name}.")
    return new or old or default


def header(request, name):
    return request.headers.get("x-model-deck-" + name) or request.headers.get("x-ownlight-" + name)


def request_headers(ident):
    return {"X-Model-Deck-Request": ident, "X-Ownlight-Request": ident}


def database(folder):
    """The state file, under whichever name this installation created it."""
    old = Path(folder) / "ownlight.sqlite"
    return old if old.is_file() else Path(folder) / "model-deck.sqlite"

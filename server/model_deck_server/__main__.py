import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from . import config, server
from .names import NameConflict, setting
from .store import StateError


def main():
    parser = argparse.ArgumentParser(prog="python -m model_deck_server", description="Run the Model Deck server.")
    parser.add_argument("--config", default=setting("CONFIG"),
                        help="the configuration file (default: $MODEL_DECK_CONFIG)")
    arguments = parser.parse_args()
    if not arguments.config:
        parser.error("name the configuration file with --config or MODEL_DECK_CONFIG.")
    try:
        loaded = config.load(arguments.config, Path.home())
    except config.ConfigError as exc:
        sys.exit(f"model-deck: {exc}")
    try:
        server.configure(loaded, os.environ)
    except (StateError, NameConflict) as exc:
        sys.exit(f"model-deck: {exc}")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Internal polls every few seconds would flood the journal.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        asyncio.run(server.serve())
    except StateError as exc:
        sys.exit(f"model-deck: {exc}")


if __name__ == "__main__":
    main()

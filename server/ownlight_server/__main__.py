import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from . import config, server


def main():
    parser = argparse.ArgumentParser(prog="python -m ownlight_server", description="Run the Ownlight server.")
    parser.add_argument("--config", default=os.environ.get("OWNLIGHT_CONFIG", os.environ.get("MODEL_DECK_CONFIG")),
                        help="the configuration file (default: $OWNLIGHT_CONFIG)")
    arguments = parser.parse_args()
    if not arguments.config:
        parser.error("name the configuration file with --config or OWNLIGHT_CONFIG.")
    try:
        loaded = config.load(arguments.config, Path.home())
    except config.ConfigError as exc:
        sys.exit(f"ownlight: {exc}")
    server.configure(loaded, os.environ)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Internal polls every few seconds would flood the journal.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    asyncio.run(server.serve())


if __name__ == "__main__":
    main()

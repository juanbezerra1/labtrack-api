"""python -m labtrack_api: start the server.

py -m labtrack_api                     http://127.0.0.1:8000, docs at /docs
py -m labtrack_api --host 0.0.0.0      reachable from other machines (do this behind HTTPS)
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

import uvicorn

from . import __version__
from .app import create_app
from .db import StartupError, verify_database
from .settings import Settings, SettingsError


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="labtrack-api", description="REST API over the labtrack-db PostgreSQL schema.")
    ap.add_argument("--version", action="version", version=f"labtrack-api {__version__}")
    ap.add_argument("--host", default="127.0.0.1", help="address to listen on (default %(default)s)")
    ap.add_argument("--port", type=int, default=8000, help="port to listen on (default %(default)s)")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(name)s: %(message)s")
    try:
        settings = Settings.from_env(os.environ)
        verify_database(settings)  # a clean message here instead of a traceback from the server's start-up
    except (SettingsError, StartupError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    uvicorn.run(create_app(settings), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())

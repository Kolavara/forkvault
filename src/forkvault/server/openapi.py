"""Deterministic OpenAPI export (``docs/openapi.json``) so Cockpit types stay locked to the API.

    python -m forkvault.server.openapi [docs/openapi.json]

A contract test regenerates the document and fails if the committed file differs.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi import FastAPI

from forkvault.server.app import create_app

DEFAULT_PATH = Path("docs") / "openapi.json"


def openapi_json(app: FastAPI | None = None) -> str:
    spec = (app or create_app(None)).openapi()
    return json.dumps(spec, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_openapi(path: Path = DEFAULT_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(openapi_json(), encoding="utf-8", newline="\n")
    return path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    write_openapi(Path(args[0]) if args else DEFAULT_PATH)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

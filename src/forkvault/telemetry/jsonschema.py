"""Deterministic JSON Schema export of the ``forkvault.event/v1`` catalog (ARCHITECTURE §12, §21).

    python -m forkvault.telemetry.jsonschema [docs/events.schema.json]

The document's root is a catalog object: ``envelope`` is the event envelope, and ``data`` maps
every event ``type`` to its payload model. The Cockpit generates its TypeScript event types from
it (``cockpit/scripts/codegen.mjs``); a contract test fails if the committed file is stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Final

from pydantic import BaseModel
from pydantic.json_schema import models_json_schema

from forkvault.telemetry.events import DATA_MODELS, EVENT_SCHEMA, EventEnvelope

DEFAULT_PATH: Final = Path("docs") / "events.schema.json"
_REF_TEMPLATE: Final = "#/$defs/{model}"


def event_catalog_schema() -> dict[str, Any]:
    models: list[tuple[type[BaseModel], Any]] = [(EventEnvelope, "serialization")]
    models += [(model, "serialization") for model in DATA_MODELS.values()]
    refs, defs = models_json_schema(models, by_alias=True, ref_template=_REF_TEMPLATE)
    data_props = {
        event_type: refs[(model, "serialization")] for event_type, model in DATA_MODELS.items()
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://forkvault.dev/schemas/event-v1.json",
        "title": "ForkVaultEventCatalog",
        "description": f"{EVENT_SCHEMA}: the envelope and the data payload of every event type.",
        "type": "object",
        "additionalProperties": False,
        "required": ["envelope", "data"],
        "properties": {
            "envelope": refs[(EventEnvelope, "serialization")],
            "data": {
                "title": "EventDataMap",
                "type": "object",
                "additionalProperties": False,
                "required": sorted(data_props),
                "properties": data_props,
            },
        },
        "$defs": defs.get("$defs", {}),
    }


def event_schema_json() -> str:
    return json.dumps(event_catalog_schema(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def write_event_schema(path: Path = DEFAULT_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(event_schema_json(), encoding="utf-8", newline="\n")
    return path


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    write_event_schema(Path(args[0]) if args else DEFAULT_PATH)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

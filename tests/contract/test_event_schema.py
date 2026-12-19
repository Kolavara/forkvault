"""The exported event-catalog JSON Schema is the Cockpit's codegen source (§12, §21)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from forkvault.cli.main import app
from forkvault.telemetry.events import DATA_MODELS
from forkvault.telemetry.jsonschema import event_catalog_schema, event_schema_json, main

REPO = Path(__file__).resolve().parents[2]


def test_committed_event_schema_matches_the_models(tmp_path: Path) -> None:
    committed = (REPO / "docs" / "events.schema.json").read_text(encoding="utf-8")
    assert committed == event_schema_json(), "stale: run `forkvault event-schema`"
    out = tmp_path / "schema" / "events.schema.json"
    assert main([str(out)]) == 0
    assert out.read_text(encoding="utf-8") == committed


def test_catalog_covers_every_event_type_and_the_envelope() -> None:
    schema = event_catalog_schema()
    data = schema["properties"]["data"]
    assert sorted(data["properties"]) == sorted(DATA_MODELS) == data["required"]
    assert schema["properties"]["envelope"] == {"$ref": "#/$defs/EventEnvelope"}
    envelope = schema["$defs"]["EventEnvelope"]
    assert "schema" in envelope["properties"]  # serialized by alias, as on the wire
    status_changed = schema["$defs"]["BranchStatusChanged"]
    assert "from" in status_changed["properties"]


def test_cli_writes_the_event_schema(tmp_path: Path) -> None:
    out = tmp_path / "events.schema.json"
    result = CliRunner().invoke(app, ["event-schema", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert json.loads(out.read_text(encoding="utf-8"))["title"] == "ForkVaultEventCatalog"

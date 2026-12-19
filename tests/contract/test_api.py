"""REST contract: every endpoint, the error shape, auth/origin checks, and OpenAPI sync (§20)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from forkvault.core.errors import (
    CommitPartialError,
    DriftDetectedError,
    EgressError,
    ForkVaultError,
    IntegrityError,
    LockHeldError,
)
from forkvault.server.app import create_app, status_for
from forkvault.server.openapi import main as openapi_main
from forkvault.server.openapi import openapi_json
from fvapi import AUTH, Api, api_for
from fvhttp import MockUpstream
from fvtest import Project, query

PY = sys.executable
REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def api(p2_project: Project) -> Iterator[Api]:
    with api_for(p2_project) as opened:
        yield opened


def _error(response: object, status: int, code: str) -> None:
    assert response.status_code == status, response.text  # type: ignore[attr-defined]
    body = response.json()  # type: ignore[attr-defined]
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == code


def _edit(api: Api, branch: str, text: str) -> str:
    step = api.vault.tool(branch)(lambda ctx, t: ctx.write_text("src/app.py", t))(text)
    assert step.node_id is not None
    return step.node_id


# ---------------------------------------------------------------------- auth & transport
def test_health_is_public_everything_else_needs_the_token(api: Api) -> None:
    anonymous = TestClient(api.client.app)
    assert anonymous.get("/api/health").json() == {"status": "ok", "version": "0.4.0"}
    _error(anonymous.get("/api/status"), 401, "FV-API-401")
    _error(anonymous.get("/api/dag", headers={"Authorization": "Bearer nope"}), 401, "FV-API-401")
    _error(anonymous.get("/api/dag", headers={"Authorization": "Basic x"}), 401, "FV-API-401")
    assert api.client.get("/api/dag").status_code == 200


def test_cross_site_origins_are_rejected(api: Api) -> None:
    evil = {"Origin": "https://evil.example"}
    _error(
        api.client.post("/api/branches/fork", json={"name": "x"}, headers=evil), 403, "FV-API-403"
    )
    assert not api.vault.services.refs.has_branch("x")
    dev = {"Origin": "http://localhost:5173"}
    assert api.client.get("/api/status", headers=dev).status_code == 200
    preflight = api.client.options(
        "/api/status",
        headers={**dev, "Access-Control-Request-Method": "GET"},
    )
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_detached_app_reports_no_vault() -> None:
    client = TestClient(create_app(None), headers=AUTH)
    _error(client.get("/api/status"), 503, "FV-API-503")
    assert client.get("/api/health").status_code == 200


def test_validation_errors_use_the_error_shape(api: Api) -> None:
    _error(api.client.get("/api/diff", params={"from_id": "main"}), 422, "FV-API-422")
    _error(
        api.client.get("/api/diff", params={"from_id": "../x", "to_id": "main"}), 422, "FV-API-422"
    )
    _error(api.client.post("/api/branches/fork", json={"name": "Bad Name"}), 422, "FV-API-422")
    _error(api.client.post("/api/branches/fork", json={"name": "ok", "x": 1}), 422, "FV-API-422")


@pytest.mark.parametrize(
    ("exc", "status"),
    [
        (LockHeldError("held"), 409),
        (DriftDetectedError("drift"), 409),
        (CommitPartialError("partial"), 409),
        (IntegrityError("bad"), 500),
        (EgressError("down"), 502),
        (ForkVaultError("generic"), 409),
    ],
)
def test_error_status_mapping(exc: ForkVaultError, status: int) -> None:
    assert status_for(exc) == status


# ---------------------------------------------------------------------- read endpoints
def test_status_reports_vault_policy_and_budget(api: Api) -> None:
    body = api.client.get("/api/status").json()
    assert body["project"] == "p2"
    assert body["run_id"] == api.vault.run_id
    assert body["active_branch"] == "main"
    assert [b["name"] for b in body["branches"]] == ["main"]
    assert body["policy"]["commands_default"] == "deny"
    assert body["policy"]["allow_hosts"] == ["127.0.0.1"]
    assert body["policy"]["databases"] == ["app"]
    assert body["budget"]["caps"]["max_http_intents"] == 5
    assert body["budget"]["spent"]["steps"] == 0
    assert body["pending_approvals"] == 0
    assert "/" not in body["project"]
    assert "\\" not in body["project"]


def test_dag_lists_branches_nodes_edges_and_alerts(api: Api, upstream: MockUpstream) -> None:
    root = api.vault.branch("main").head
    first = _edit(api, "main", "print(1)\n")
    api.vault.fork("side")
    side = _edit(api, "side", "print(2)\n")
    leak = api.vault.http("side", "POST", f"{upstream.url}/x", body=b"sk-ant-api03-" + b"A" * 40)
    assert leak.status == "denied"
    dag = api.client.get("/api/dag").json()
    assert dag["baseline"] == root
    assert [n["node_id"] for n in dag["nodes"]] == [root, first, side]  # (seq, id) order
    assert {(e["parent"], e["child"]) for e in dag["edges"]} == {(root, first), (first, side)}
    by_id = {n["node_id"]: n for n in dag["nodes"]}
    assert by_id[side]["fs_changes"] == 1
    assert by_id[side]["branch_at_creation"] == "side"
    assert by_id[side]["usage"]["usd"] == "0"
    branches = {b["name"]: b for b in dag["branches"]}
    assert branches["side"]["head"] == side
    assert branches["side"]["alerts"]["warn"] >= 1
    assert branches["side"]["alerts"]["secrets"] >= 1
    assert branches["main"]["alerts"]["secrets"] == 0
    assert upstream.requests == []


def test_node_detail_and_lookup_errors(api: Api) -> None:
    node_id = _edit(api, "main", "print('detail')\n")
    body = api.client.get(f"/api/nodes/{node_id}").json()
    assert body["summary"]["node_id"] == node_id
    assert body["node"]["kind"] == "step"
    assert [f["path"] for f in body["files"]] == ["src/app.py"]
    assert body["decisions"][0]["effect"] == "allow"
    assert body["db"] == []
    assert body["intents"] == []
    root = api.vault.node(node_id).parents[0]
    assert api.client.get(f"/api/nodes/{root}").json()["summary"]["kind"] == "root"
    _error(api.client.get("/api/nodes/sha256:" + "0" * 64), 404, "FV-INT-002")
    _error(api.client.get("/api/nodes/zzzz"), 400, "FV-BR-005")


def test_diff_is_unified_over_files_db_and_http(api: Api, upstream: MockUpstream) -> None:
    api.vault.fork("exp")
    _edit(api, "exp", "print('exp')\n")
    sql = api.vault.tool("exp")(lambda ctx: ctx.db("app").execute("DELETE FROM notes"))
    assert sql().ok
    assert api.vault.http("exp", "POST", f"{upstream.url}/v1/charges", body=b"{}").ok
    body = api.client.get(
        "/api/diff", params={"from_id": "main", "to_id": "exp", "patch": True}
    ).json()
    comparison = body["comparison"]
    assert comparison["merge_base"] == api.vault.branch("main").head
    assert [f["path"] for f in comparison["files"]] == ["src/app.py"]
    assert {d["op"] for d in comparison["db"]} == {"delete"}
    assert [e["intent"]["method"] for e in comparison["http_only_in_to"]] == ["POST"]
    assert comparison["http_only_in_from"] == []
    assert comparison["http_shared"] == 0
    assert "+print('exp')" in body["patches"]["src/app.py"]
    plain = api.client.get("/api/diff", params={"from_id": "exp", "to_id": "main"}).json()
    assert plain["patches"] == {}
    assert len(plain["comparison"]["http_only_in_from"]) == 1
    _error(
        api.client.get("/api/diff", params={"from_id": "nope", "to_id": "main"}), 400, "FV-BR-005"
    )
    assert upstream.requests == []


# ---------------------------------------------------------------------- branch operations
def test_fork_and_rollback_endpoints(api: Api) -> None:
    root = api.vault.branch("main").head
    created = api.client.post("/api/branches/fork", json={"name": "trial", "from_ref": "main"})
    assert created.status_code == 201
    assert created.json()["head"] == root
    _error(api.client.post("/api/branches/fork", json={"name": "trial"}), 409, "FV-BR-001")
    _edit(api, "trial", "print('t')\n")
    back = api.client.post("/api/branches/trial/rollback", json={"target": root})
    assert back.status_code == 200
    assert back.json()["head"] == root
    other = _edit(api, "main", "print('m')\n")
    _error(
        api.client.post("/api/branches/trial/rollback", json={"target": other}), 400, "FV-BR-005"
    )
    _error(api.client.post("/api/branches/ghost/rollback", json={"target": root}), 404, "FV-BR-004")
    ws = api.vault.workspace("trial") / "src" / "app.py"
    assert ws.read_text(encoding="utf-8") == "print('hello')\n"


@pytest.mark.commits
def test_commit_and_recover_endpoints(api: Api, p2_project: Project) -> None:
    sql = api.vault.tool("main")(lambda ctx: ctx.db("app").execute("DELETE FROM notes"))
    assert sql().ok
    assert query(p2_project.db_path, "SELECT count(*) FROM notes") == [(2,)]
    _error(api.client.post("/api/branches/ghost/commit", json={}), 404, "FV-BR-004")
    done = api.client.post("/api/branches/main/commit", json={"approved": True})
    assert done.status_code == 200, done.text
    assert done.json()["outcome"] == "COMMITTED"
    assert done.json()["touched"]["db"] != []
    assert done.json()["touched"]["fs"] == []
    assert query(p2_project.db_path, "SELECT count(*) FROM notes") == [(0,)]
    _error(api.client.post("/api/branches/main/commit", json={}), 409, "FV-BR-006")
    assert api.client.post("/api/branches/main/recover").json() == {"actions": []}
    _error(api.client.post("/api/branches/ghost/recover"), 404, "FV-BR-004")


def test_approval_endpoints_errors(api: Api) -> None:
    assert api.client.get("/api/approvals").json() == {"approvals": []}
    _error(
        api.client.post("/api/approvals/apr_" + "0" * 20, json={"approved": True}),
        404,
        "FV-APR-003",
    )
    _error(api.client.post("/api/approvals/apr_..x", json={"approved": True}), 404, "FV-APR-003")
    _error(api.client.post("/api/approvals/..%2Fx", json={"approved": True}), 404, "FV-API-404")


# ---------------------------------------------------------------------- static assets / OpenAPI
def test_cockpit_build_is_served_when_present(p2_project: Project, tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<h1>cockpit</h1>", encoding="utf-8")
    with api_for(p2_project, static_dir=dist) as opened:
        assert opened.client.get("/").text == "<h1>cockpit</h1>"
        assert opened.client.get("/api/health").status_code == 200


def test_committed_openapi_matches_the_app(tmp_path: Path) -> None:
    committed = (REPO / "docs" / "openapi.json").read_text(encoding="utf-8")
    assert committed == openapi_json(), "docs/openapi.json is stale: run `forkvault openapi`"
    out = tmp_path / "spec" / "openapi.json"
    assert openapi_main([str(out)]) == 0
    assert out.read_text(encoding="utf-8") == committed
    paths = set(__import__("json").loads(committed)["paths"])
    assert paths == {
        "/api/health",
        "/api/status",
        "/api/dag",
        "/api/nodes/{node_id}",
        "/api/diff",
        "/api/approvals",
        "/api/approvals/{approval_id}",
        "/api/branches/fork",
        "/api/branches/{name}/rollback",
        "/api/branches/{name}/commit",
        "/api/branches/{name}/recover",
    }

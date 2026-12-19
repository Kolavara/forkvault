"""FastAPI control & telemetry server for the Cockpit (ARCHITECTURE §16, §20).

``create_app(state)`` builds the app; ``create_app(None)`` builds a detached app (used to export
the OpenAPI document). Every ForkVault error becomes ``{"error": {"code", "message"}}`` with an
HTTP status derived from its class; nothing returns a traceback.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from forkvault.core import errors as fv
from forkvault.core.models import Branch
from forkvault.core.models.views import DagView
from forkvault.server import views
from forkvault.server.deps import DEV_ORIGINS, ServerState, get_state, require_auth
from forkvault.server.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    ApprovalList,
    CommitRequest,
    CommitResponse,
    DiffResponse,
    ErrorResponse,
    ForkRequest,
    Health,
    NodeDetail,
    RecoverResponse,
    RecoveryItem,
    RollbackRequest,
    StatusResponse,
)
from forkvault.server.ws import router as ws_router

API_VERSION: Final = "0.4.0"
REF_PATTERN: Final = r"^[A-Za-z0-9:._-]{1,128}$"

# Most specific class first: the first match wins.
_STATUS: Final[tuple[tuple[type[fv.ForkVaultError], int], ...]] = (
    (fv.ObjectMissingError, 404),
    (fv.BranchNotFoundError, 404),
    (fv.ApprovalNotFoundError, 404),
    (fv.IntegrityError, 500),
    (fv.InvalidTargetError, 400),
    (fv.ConfigError, 400),
    (fv.CanonicalizationError, 400),
    (fv.PolicyDeniedError, 403),
    (fv.ApprovalRequiredError, 403),
    (fv.ApprovalRejectedError, 403),
    (fv.EgressError, 502),
)
_ERRORS: Final[dict[int | str, dict[str, Any]]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409, 422, 500)
}

Auth = Depends(require_auth)
State = Annotated[ServerState, Depends(get_state)]
Ref = Annotated[str, Query(pattern=REF_PATTERN)]


def status_for(exc: fv.ForkVaultError) -> int:
    for cls, code in _STATUS:
        if isinstance(exc, cls):
            return code
    return 409  # concurrency, branch state, drift, commit failure / partial, DB errors


def _error(status: int, code: str, message: str) -> JSONResponse:
    body = ErrorResponse.model_validate({"error": {"code": code, "message": message}})
    return JSONResponse(body.model_dump(), status_code=status)


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(fv.ForkVaultError)
    async def forkvault_error(_request: Request, exc: fv.ForkVaultError) -> JSONResponse:
        return _error(status_for(exc), exc.code, exc.message)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        response = _error(exc.status_code, f"FV-API-{exc.status_code}", str(exc.detail))
        response.headers.update(exc.headers or {})
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = ", ".join(".".join(str(p) for p in e.get("loc", ())) for e in exc.errors())
        return _error(422, "FV-API-422", f"invalid request: {fields}")


# ---------------------------------------------------------------------- routes
router = APIRouter(prefix="/api", responses=_ERRORS)


@router.get("/health", response_model=Health)
def health() -> Health:
    return Health(version=API_VERSION)


@router.get("/status", response_model=StatusResponse, dependencies=[Auth])
def status(state: State) -> StatusResponse:
    return views.status(state.vault, state.active_branch, len(state.approvals.pending()))


@router.get("/dag", response_model=DagView, dependencies=[Auth])
def dag(state: State) -> DagView:
    return state.vault.dag()


@router.get("/nodes/{node_id}", response_model=NodeDetail, dependencies=[Auth])
def node(node_id: str, state: State) -> NodeDetail:
    return views.node_detail(state.vault, node_id)


@router.get("/diff", response_model=DiffResponse, dependencies=[Auth])
def diff(from_id: Ref, to_id: Ref, state: State, patch: bool = False) -> DiffResponse:
    return views.diff(state.vault, from_id, to_id, patch=patch)


@router.get("/approvals", response_model=ApprovalList, dependencies=[Auth])
def approvals(state: State) -> ApprovalList:
    return ApprovalList(approvals=state.approvals.pending())


@router.post(
    "/approvals/{approval_id}", response_model=ApprovalDecisionResponse, dependencies=[Auth]
)
def decide(
    approval_id: str, body: ApprovalDecisionRequest, state: State
) -> ApprovalDecisionResponse:
    reason = body.reason or ("approved" if body.approved else "rejected")
    pending = state.approvals.resolve(
        approval_id, approved=body.approved, by=body.by, reason=reason
    )
    return ApprovalDecisionResponse(approval=pending, approved=body.approved)


@router.post("/branches/fork", response_model=Branch, status_code=201, dependencies=[Auth])
def fork(body: ForkRequest, state: State) -> Branch:
    return state.vault.fork(body.name, body.from_ref)


@router.post("/branches/{name}/rollback", response_model=Branch, dependencies=[Auth])
def rollback(name: str, body: RollbackRequest, state: State) -> Branch:
    return state.vault.rollback(name, body.target)


@router.post("/branches/{name}/commit", response_model=CommitResponse, dependencies=[Auth])
def commit(name: str, body: CommitRequest, state: State) -> CommitResponse:
    result = state.vault.commit(name, approved=body.approved)
    return CommitResponse(
        outcome=result.outcome,
        commit_id=result.commit_id,
        new_baseline=result.new_baseline,
        touched=result.touched,
        flushed=result.flushed,
    )


@router.post("/branches/{name}/recover", response_model=RecoverResponse, dependencies=[Auth])
def recover(name: str, state: State) -> RecoverResponse:
    state.vault.branch(name)  # 404 for unknown branches
    actions = [
        RecoveryItem(commit_id=a.commit_id, previous_state=a.previous_state, outcome=a.outcome)
        for a in state.vault.recover(name)
    ]
    return RecoverResponse(actions=actions)


# ---------------------------------------------------------------------- app factory
def create_app(state: ServerState | None = None) -> FastAPI:
    app = FastAPI(
        title="ForkVault Cockpit API",
        version=API_VERSION,
        description="Local control and telemetry API for the ForkVault Cockpit (loopback only).",
    )
    app.state.fv = state
    origins = sorted(state.allowed_origins) if state is not None else list(DEV_ORIGINS)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )
    _install_error_handlers(app)
    app.include_router(router)
    app.include_router(ws_router)
    static = state.static_dir if state is not None else None
    if static is not None and static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True), name="cockpit")
    return app


def default_static_dir() -> Path:
    """``cockpit/dist`` of the ForkVault source checkout (served only if it exists)."""
    return Path(__file__).resolve().parents[3] / "cockpit" / "dist"

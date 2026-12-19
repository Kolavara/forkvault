"""``WS /ws/telemetry``: recent history, then the live event stream (ARCHITECTURE §12, §20).

Query parameters: ``token`` (required), ``run_id`` and ``after_seq`` (optional backfill
filter: only events of that run with ``seq > after_seq``). Each frame is one
``forkvault.event/v1`` envelope as JSON text. Close codes: 4401 bad token, 4403 bad origin.
"""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from forkvault.server.deps import state_of
from forkvault.server.hub import Subscription, matches
from forkvault.telemetry.events import EventEnvelope

router = APIRouter()

CLOSE_UNAUTHORIZED = 4401
CLOSE_FORBIDDEN_ORIGIN = 4403


@router.websocket("/ws/telemetry")
async def telemetry(
    websocket: WebSocket,
    token: str | None = None,
    run_id: str | None = None,
    after_seq: int = 0,
) -> None:
    state = state_of(websocket)
    if not state.origin_ok(websocket.headers.get("origin")):
        await websocket.close(code=CLOSE_FORBIDDEN_ORIGIN)
        return
    if not state.token_ok(token):
        await websocket.close(code=CLOSE_UNAUTHORIZED)
        return
    await websocket.accept()
    backlog, sub = state.hub.subscribe(
        asyncio.get_running_loop(), run_id=run_id, after_seq=after_seq
    )
    try:
        for event in backlog:
            await websocket.send_text(event.to_json())
        await _stream(websocket, sub, run_id, after_seq)
    finally:
        state.hub.unsubscribe(sub)


async def _stream(
    websocket: WebSocket, sub: Subscription, run_id: str | None, after_seq: int
) -> None:
    """Forward live events until the client disconnects (watched by a receive task)."""
    receiver = asyncio.create_task(_until_disconnect(websocket))
    try:
        while not receiver.done():
            getter: asyncio.Task[EventEnvelope] = asyncio.create_task(sub.queue.get())
            done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if getter not in done:
                getter.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await getter
                return
            event = getter.result()
            if matches(event, run_id, after_seq):
                await websocket.send_text(event.to_json())
    finally:
        receiver.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await receiver


async def _until_disconnect(websocket: WebSocket) -> None:
    """Client frames are ignored (the stream is one-way); returns when the client leaves."""
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        return

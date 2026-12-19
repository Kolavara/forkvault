"""Minimal HTTP/1.1 framing for the staging proxy: one request per connection, bounded sizes.

Supports absolute-form (forward proxy), origin-form (base-URL rewrite mode), and ``CONNECT``
authority-form request targets; ``Content-Length`` and ``chunked`` request bodies.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Final

from forkvault.core.errors import EgressError
from forkvault.core.exchange import Headers, HttpReply

MAX_HEAD: Final = 64 * 1024
MAX_BODY: Final = 16 * 1024 * 1024
_REASONS: Final = {
    200: "OK",
    400: "Bad Request",
    403: "Forbidden",
    407: "Proxy Authentication Required",
    413: "Payload Too Large",
    502: "Bad Gateway",
}


class WireError(EgressError):
    default_code = "FV-HTTP-001"


@dataclass(frozen=True)
class RequestHead:
    method: str
    target: str
    headers: Headers

    def header(self, name: str) -> str | None:
        wanted = name.lower()
        for key, value in self.headers:
            if key.lower() == wanted:
                return value
        return None


def parse_head(raw: bytes) -> RequestHead:
    try:
        text = raw.decode("iso-8859-1")
    except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 decodes every byte
        raise WireError("undecodable request head") from exc
    lines = text.split("\r\n")
    parts = lines[0].split(" ")
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise WireError("malformed request line")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not name or name != name.strip():
            raise WireError("malformed header line")
        headers.append((name, value.strip()))
    return RequestHead(parts[0].upper(), parts[1], tuple(headers))


async def read_head(reader: asyncio.StreamReader) -> RequestHead:
    try:
        raw = await reader.readuntil(b"\r\n\r\n")
    except asyncio.LimitOverrunError as exc:
        raise WireError("request head too large") from exc
    return parse_head(raw[:-4])


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    body = bytearray()
    while True:
        size_line = (await reader.readuntil(b"\r\n"))[:-2].split(b";")[0]
        try:
            size = int(size_line, 16)
        except ValueError as exc:
            raise WireError("malformed chunk size") from exc
        if size == 0:
            while (await reader.readuntil(b"\r\n")) != b"\r\n":
                pass  # discard trailers
            return bytes(body)
        if len(body) + size > MAX_BODY:
            raise WireError("request body too large", code="FV-HTTP-002")
        body += await reader.readexactly(size)
        await reader.readexactly(2)


async def read_body(reader: asyncio.StreamReader, head: RequestHead) -> bytes:
    if (head.header("transfer-encoding") or "").lower() == "chunked":
        return await _read_chunked(reader)
    length_text = head.header("content-length")
    if length_text is None:
        return b""
    try:
        length = int(length_text)
    except ValueError as exc:
        raise WireError("malformed content-length") from exc
    if length < 0 or length > MAX_BODY:
        raise WireError("request body too large", code="FV-HTTP-002")
    return await reader.readexactly(length)


def render(reply: HttpReply, *, extra: Headers = ()) -> bytes:
    reason = _REASONS.get(reply.status, "Status")
    lines = [f"HTTP/1.1 {reply.status} {reason}"]
    lines += [f"{k}: {v}" for k, v in (*reply.headers, *extra)]
    lines += [f"content-length: {len(reply.body)}", "connection: close", "", ""]
    return "\r\n".join(lines).encode("utf-8") + reply.body

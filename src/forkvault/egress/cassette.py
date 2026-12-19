"""GET/HEAD record/replay store (ARCHITECTURE §6.3 ``read_mode``), under ``.forkvault/cassettes/``.

Keys are ``H(["fv-cassette", METHOD, url])`` where ``url`` has binding canaries replaced by
placeholders, so a recording made in one run replays in the next (canaries are per run).
Each entry is a self-contained JSON document (body inline, base64), so cassette files can be
copied between vaults or checked in as offline fixtures.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

from forkvault.core.exchange import HttpReply
from forkvault.core.fsutil import atomic_write_bytes
from forkvault.core.hashing import TAG_BLOB, hash_obj


class Cassette:
    def __init__(self, directory: Path) -> None:
        self._dir = directory

    def _path(self, method: str, url: str) -> Path:
        key = hash_obj(TAG_BLOB, ["fv-cassette", method.upper(), url]).removeprefix("sha256:")
        return self._dir / f"{key}.json"

    def get(self, method: str, url: str) -> HttpReply | None:
        path = self._path(method, url)
        if not path.is_file():
            return None
        entry = json.loads(path.read_text(encoding="utf-8"))
        body = base64.b64decode(entry["body"])
        headers = tuple((str(k), str(v)) for k, v in entry["headers"])
        return HttpReply(int(entry["status"]), headers, body)

    def put(self, method: str, url: str, reply: HttpReply) -> None:
        body = base64.b64encode(reply.body).decode("ascii")
        entry = {"status": reply.status, "headers": [list(h) for h in reply.headers], "body": body}
        data = json.dumps(entry, sort_keys=True, indent=2).encode("utf-8")
        atomic_write_bytes(self._path(method, url), data)

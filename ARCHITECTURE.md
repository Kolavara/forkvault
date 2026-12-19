# ForkVault — Architecture Specification (v0.5, Phase 5)

> Local-first, cross-platform **Transactional Sandbox**, **Time-Travel DAG**, and **Egress Firewall**
> for AI agents. One transactional boundary over three mutation surfaces: **Filesystem**,
> **Database** (SQLite; adapter interface for Postgres), and **Outbound HTTP**.

This document is normative. Words **MUST / MUST NOT / SHOULD / MAY** follow RFC 2119.
Invariants are numbered (`I-xx`) and are referenced by tests and by `CLAUDE.md`.

---

## 0. Scope, guarantees, and threat model

### 0.1 Goals
1. No real side effect on any declared surface before an explicit `ATOMIC_COMMIT`.
2. Every agent step produces an immutable, content-addressed checkpoint; any checkpoint can be
   diffed, rolled back to, or forked into a parallel branch.
3. Secrets present in the environment or repository cannot leave the machine through any
   intercepted channel, and the agent never needs to hold a real credential value.
4. A hard, pre-checked cost/step ceiling per run.
5. Protocol-agnostic: plain Python tool functions, subprocess/CLI, HTTP clients; MCP is an optional
   thin wrapper and core code never imports MCP.

### 0.2 Non-goals (v1)
- ForkVault is **not** an OS sandbox, VM, or container. It does not stop a hostile native binary
  from writing to an absolute path outside the branch workspace or opening a raw socket.
- ForkVault is **not** a distributed transaction coordinator. Remote HTTP effects cannot be rolled
  back once flushed (see §8 — Last-Resource commit).
- No branch **merge** in v1 (the `Node.parents` field is a tuple to reserve it).

### 0.3 Trust boundary table

| Surface | Guarantee | Mechanism | Residual risk (documented, tested as "known bypass") |
|---|---|---|---|
| Files under project root | **Strong**: live tree untouched until commit | Agent works only in a materialized branch workspace; real root path is never handed to the agent | A subprocess using an absolute path to the real root. Mitigated (not contained) by command policy + argv path scanning. Full containment needs an OS sandbox hook (`sandbox:` reserved key). |
| Declared SQLite DBs | **Strong** | Branch-private DB copy + per-step SAVEPOINT | Undeclared DB files are treated as ordinary files (FS surface). |
| HTTP via ForkVault transport / proxy | **Strong** for in-process `httpx` and proxy-respecting clients | `EgressGate` (single decision point) behind an `httpx` transport and a loopback `aiohttp` proxy | Clients that ignore `HTTP(S)_PROXY` or use raw sockets are not intercepted. Recommend OS/container egress rules in addition. |
| HTTPS through proxy | Host-level only, unless `tls_intercept: true` | `CONNECT` gating; optional per-run ephemeral CA injected into the subprocess env only | Pinned-certificate clients fail closed when interception is on. |
| Secrets | Real values never enter the agent's env when scrubbed; known values blocked on egress | Canary substitution + literal + pattern scanning (§10) | Agent may *read* a secret from a file in the workspace; it still cannot send it through an intercepted channel. |
| MCP tool calls (client bridge) | Policy, secret scan of arguments, telemetry, and a checkpoint per call (§20) | `adapters/mcp.McpToolBridge` runs each call as a step | The remote MCP server's own side effects are not intercepted unless that server runs under `vault.run` (subprocess surface + staging proxy). |
| Model channel (live agent, §22) | Every model call is an `llm.call` step (budget pre-check + reconcile); every `tool_use` is a step; the task text and every tool result pass the shield's `redact` before entering the conversation | `agents/anthropic_agent.py`: the SDK's HTTPS connection to the Claude API is the one sanctioned outbound connection that does not pass `EgressGate` (a mutating POST to the model API cannot be staged) | Workspace content that matches no secret rule is sent to the model provider when a tool reads it. Use `deny_read` for sensitive paths. |

---

## 1. Repository layout

```
forkvault/
├── pyproject.toml                # build (hatchling), deps, ruff/mypy/pytest/coverage config
├── forkvault.yaml                # sample policy (schema in §9)
├── ARCHITECTURE.md               # this file (normative)
├── CLAUDE.md                     # commands, invariants, phase gates
├── .gitignore
├── src/forkvault/
│   ├── __init__.py               # public facade re-exports (Phase 1: Vault, ToolContext)
│   ├── py.typed
│   ├── runtime.py                # P1 — wiring: builds Vault + surfaces (outside core: core never imports surfaces)
│   ├── core/                     # P1 — DAG, CAS, hashing, lifecycle, commit coordinator
│   │   ├── hashing.py            #   canonical JSON + domain-separated SHA-256 (§3)
│   │   ├── relpath.py            #   pure RelPath normalization (§6.1; string-only, no FS access)
│   │   ├── models/               #   pydantic v2 frozen models (§4), one module per concept
│   │   │   └── views.py          #   P3 — derived read models: NodeSummary, DagView, Comparison
│   │   ├── cas.py                #   content-addressed object store (§5)
│   │   ├── refs.py               #   branch refs, compare-and-swap head updates, file locks
│   │   ├── dag.py                #   ancestry, ancestor tests, traversal
│   │   ├── index.py              #   P3 — derived, rebuildable SQLite DAG index (I-11)
│   │   ├── compare.py            #   P3 — cross-branch diff (files + DB rows + staged intents)
│   │   ├── parallel.py           #   P3 — fork N branches from one checkpoint; run them concurrently
│   │   ├── approval_queue.py     #   P3 — file-backed approval queue + `QueueBroker` (Cockpit/REST)
│   │   ├── surface.py            #   `Surface` protocol + StepScope / SurfaceResult / PreparedSurface
│   │   ├── context.py            #   `ToolContext` (in-process tool API)
│   │   ├── services.py           #   shared service bundle, quarantine guard
│   │   ├── lifecycle.py          #   step state machine (§7)
│   │   ├── branch_ops.py         #   fork / rollback / verify (I-04) / log / diff
│   │   ├── journal.py            #   commit journal state machine (§8)
│   │   ├── commit.py             #   commit coordinator + recovery (§8)
│   │   ├── vault.py              #   `Vault` facade (step/tool/run/http/llm/fork/rollback/commit/verify)
│   │   ├── step_commit.py        #   P2 — CHECKPOINT half of the lifecycle (node, usage, deferred events)
│   │   ├── intercept.py          #   P2 — INTERCEPT: subjects, policy verdict, secret scan of args
│   │   ├── scan_writes.py        #   P2 — post-STAGE secret scan of file writes (warn/block/off)
│   │   ├── exchange.py           #   P2 — Proc/Http/IntentFlusher protocols + request/reply DTOs
│   │   ├── approval.py           #   P2 — ApprovalBroker protocol, brokers, timeout, `Approvals`
│   │   ├── intents.py            #   P2 — IntentQueue (per-branch intent logs + global status sidecar)
│   │   ├── commit_flush.py       #   P2 — commit FLUSHING phase (plan, flush, partial report)
│   │   ├── layout.py, fsutil.py  #   `.forkvault/` layout; atomic writes, safe joins
│   │   ├── ids.py, clock.py      #   injected IdProvider / Clock (only place randomness/time live)
│   │   └── errors.py             #   error hierarchy + stable codes (§15)
│   ├── policy/                   # P1 — forkvault.yaml schema, loader, evaluation engine
│   │   ├── schema.py, loader.py, engine.py, matchers.py
│   │   ├── budget.py             #   pure budget evaluators (pricing, step/token/USD caps)
│   │   └── ledger.py             #   P2 — RunLedger: per-run spend, caps, persisted run.json
│   ├── fs/                       # P1 — workspace staging
│   │   ├── paths.py              #   FS-aware escape checks: safe joins, symlink targets, case collisions
│   │   ├── tree.py               #   flat path map ⇄ Merkle Tree objects
│   │   ├── selector.py           #   tracked-path selector (include/exclude/state dir/DB files)
│   │   ├── surface.py            #   `FsSurface` (Surface protocol implementation)
│   │   ├── materialize.py        #   reflink → copy (hardlink for read-only paths only)
│   │   ├── reflink.py            #   ctypes FICLONE (Linux) / clonefile (macOS)
│   │   ├── scanner.py            #   change detection (stat fast path + hash)
│   │   ├── diff.py               #   on-demand unified diffs
│   │   └── apply.py              #   commit-time apply to live root
│   ├── db/                       # P1 (pulled forward from P2) — database surface
│   │   ├── adapter.py            #   `DbAdapter` Protocol (§6.2) + `SqliteAdapter`
│   │   ├── sqlite_snapshot.py    #   logical snapshots + restore
│   │   ├── sqlite_diff.py, sqlite_apply.py, authorizer.py, codec.py, sql.py
│   │   ├── surface.py            #   `DbSurface` (Surface protocol implementation)
│   │   └── postgres_adapter.py   #   P5 optional (extra: [postgres])
│   ├── proc/                     # P2 — the ONLY module that spawns processes
│   │   ├── runner.py             #   ProcRunner: gate → approve → spawn (argv, no shell) → capture
│   │   ├── env.py                #   scrubbed child env: passthrough, canaries, proxy + base-URL vars
│   │   ├── tree.py               #   P3 — process-tree containment (Job Object / process group)
│   │   └── argv.py               #   argv validation, live-root / `..` reference checks
│   ├── egress/                   # P2 (pulled forward from P3) — outbound HTTP firewall + staging
│   │   ├── gate.py               #   EgressGate: the ONLY egress decision point
│   │   ├── transport.py          #   httpx AsyncBaseTransport → gate
│   │   ├── proxy.py, wire.py     #   asyncio-streams loopback proxy (HTTP, CONNECT, base-URL) → gate
│   │   ├── upstream.py           #   the ONLY httpx client that reaches the network
│   │   ├── reads.py, cassette.py #   GET/HEAD passthrough / record / replay
│   │   ├── synthetic.py, bindings.py, flush.py
│   │   └── tls.py                #   (deferred, §17.5) optional ephemeral CA (extra: [tls])
│   ├── shield/                   # P2 — secret shield (budget lives in policy/)
│   │   ├── patterns.py           #   built-in rules, entropy heuristic, canary/placeholder regexes
│   │   ├── known.py              #   known secret set, canary minting, encoded needles
│   │   └── scanner.py            #   `Shield`: scan, redact, placeholders, bound-host injection
│   ├── telemetry/                # P1 — event models (JSON contract), bus, JSONL sink
│   │   ├── events.py, bus.py, sink_jsonl.py, schema_export.py (P4)
│   ├── adapters/                 # integration surfaces (protocol-agnostic)
│   │   ├── tools.py              #   P1 @vault.tool decorator + ToolContext
│   │   ├── session.py            #   P3 — Python SDK: ForkVaultSession, @vault_tool, agent_result
│   │   └── mcp.py                #   P3 — optional thin MCP adapter (lazy `mcp` import; extra: [mcp])
│   ├── agents/
│   │   ├── scripted.py           #   P2 — deterministic scripted agent (tests, demos)
│   │   ├── anthropic_agent.py    #   P5 — live Claude manual tool-use loop (extra: [anthropic], lazy import)
│   │   ├── claude_wire.py        #   P5 — request shape guard, response parsing by block.type, usage
│   │   └── claude_tools.py       #   P5 — tool specs + strict input models; tool_use → one step each
│   ├── server/                   # P3 (pulled forward from P4) — FastAPI REST + WebSocket
│   │   ├── app.py                #   app factory, routes, error mapping, CORS, static cockpit/dist
│   │   ├── schemas.py            #   REST request/response models (exported as docs/openapi.json)
│   │   ├── deps.py               #   ServerState, bearer token, Origin allow-list, loopback check
│   │   ├── ws.py, hub.py         #   WS /ws/telemetry; TelemetryHub (bus sink + JSONL tailer)
│   │   ├── views.py              #   vault state → response models
│   │   ├── launch.py, openapi.py #   `forkvault serve` wiring; deterministic OpenAPI export
│   └── cli/                      # P1 — typer + rich
│       └── main.py               #   forkvault init|status|log|diff|compare|fork|rollback|commit|run|recover|serve|openapi|event-schema
├── docs/openapi.json             # P3 — committed API contract (a contract test fails on drift)
├── docs/events.schema.json       # P4 — telemetry JSON Schema from telemetry/events.py (drift-tested)
├── tests/
│   ├── unit/                     # pure, fast, no I/O beyond tmp_path
│   ├── integration/              # multi-surface scenarios with scripted agents, loopback mocks
│   ├── contract/                 # telemetry JSON Schema + golden hash vectors
│   ├── fixtures/claude/          # P5 — recorded-shape Messages API responses (offline agent tests)
│   └── live/                     # P5 only; marker `live`; opt-in (FORKVAULT_LIVE=1 + credentials)
├── bench/                        # P5 — offline benchmark suite: `python -m bench.run` → results.json, RESULTS.md
├── .github/workflows/ci.yml      # P5 — Python gate (3 OS × 3.12/3.13) + Cockpit gate + manual live job
├── cockpit/                      # P4 — React + TypeScript + Vite (DESIGN.md is its UI spec)
│   ├── scripts/codegen.mjs       #   docs/*.json -> src/api/generated/*.ts (`--check` = drift gate)
│   └── src/{api,lib,state,hooks,components}/
└── examples/                     # P1+ runnable offline demos
```

Rules: one concept per module; modules ≤ 400 lines; `core/` MUST NOT import `egress/`, `db/`,
`proc/`, `server/`, `agents/` (dependency direction: surfaces → core, never core → surface; the
lifecycle talks to surfaces through the `Surface` Protocol in §6).

---

## 2. Glossary

| Term | Meaning |
|---|---|
| **Live world** | The real project directory, real databases, and real remote endpoints. |
| **Baseline** | Root `Node` capturing the live world at `forkvault init` / last commit. |
| **Run** | One agent execution session (`run_id`), bound to one policy digest and one budget. |
| **Branch** | Mutable named pointer to a head `Node` + a private materialized sandbox. |
| **Node** | Immutable, content-addressed checkpoint (one per successful step). |
| **Step** | One intercepted agent action executed through the lifecycle (§7). |
| **Surface** | FS, DB, or HTTP — each implements the `Surface` Protocol. |
| **Intent** | A staged mutating HTTP request (`HttpIntent`) awaiting commit. |
| **Commit** | Converging the live world from Baseline to a branch head and flushing intents (§8). |

---

## 3. Content addressing (hash specification)

- Algorithm: **SHA-256** (`hashlib`, available on every platform). Encoded as
  `"sha256:" + 64 lowercase hex`. Displayed short form: first 12 hex chars.
- **Domain separation:** `H(tag, payload) = sha256(tag_utf8 || 0x00 || payload)`. Tags are
  versioned: `fv.blob.v1`, `fv.tree.v1`, `fv.dbtable.v1`, `fv.db.v1`, `fv.dbmanifest.v1`,
  `fv.intent.v1`, `fv.intentlog.v1`, `fv.deltaset.v1`, `fv.decision.v1`, `fv.action.v1`,
  `fv.state.v1`, `fv.node.v1`, `fv.run.v1`, `fv.event.v1`, `fv.policy.v1`.
  (Phase 1 added `fv.db.v1` — one database's manifest, `fv.action.v1` — the `ActionDigest` id
  referenced by `PolicyDecision.action`, and `fv.policy.v1` — the policy digest.)
- **Canonical JSON** (for every hashed structured object):
  UTF-8, `sort_keys=True`, separators `(",", ":")`, `ensure_ascii=False`, NFC-normalized strings,
  **no floats** (floats are encoded `{"$f": "<repr>"}`; money is a decimal string),
  bytes encoded `{"$b": "<base64>"}` or by CAS reference `{"$blob": "sha256:..."}`,
  tuples/lists preserve order, `None` → `null`. Datetimes are never part of hashed bodies.
  Non-string keys, keys that collide after NFC, and unknown types are rejected (`FV-INT-003`).
- Composite inputs are hashed as canonical JSON arrays, never by string concatenation:
  `StateDigest.root = H(fv.state.v1, canon([fs_root, db_root, http_root]))`,
  `event_id = "evt_" + hex20(H(fv.event.v1, canon([run_id, seq])))`,
  `ActionDigest.args_hash = H(fv.blob.v1, canon(args))`, secret fingerprints
  `"fp:" + short(H(fv.blob.v1, value))`.
- **Golden vectors** for every tag are committed under `tests/contract/` in Phase 1 and MUST NOT
  change without a tag version bump (`I-03`).

### 3.1 Merkle structure

```
Node.id = H(fv.node.v1, canon(NodeBody))
  └─ state: StateDigest.root = H(fv.state.v1, fs_root ‖ db_root ‖ http_root)
       ├─ fs_root   = hash of root Tree      (git-like: Tree → {name: (kind, mode, hash)})
       │                └─ blobs = H(fv.blob.v1, file_bytes)
       ├─ db_root   = H(fv.dbmanifest.v1, canon(DbRoot{dbs: sorted [(alias, db_digest)]}))
       │                └─ db_digest = H(fv.db.v1, canon(DbManifest{tables: sorted [(name, table_hash)],
       │                                                        schema_objects: indexes/views/triggers}))
       │                   table_hash = H(fv.dbtable.v1, canon(DbTable{name, sql, columns, pk,
       │                                                         rows ordered by PK, codec-encoded}))
       └─ http_root = H(fv.intentlog.v1, canon(ordered [intent_id, ...]))
```

Per-directory trees give structural sharing (unchanged subtrees dedupe) and O(changed) diffs.
An empty surface has a fixed, well-known digest (hash of the empty tree / manifest / log).

---

## 4. Data structures and invariants (pydantic v2)

All hashed models are `frozen=True, extra="forbid", strict=True`. Mutable lifecycle data lives in
**sidecar** records that are never part of a hash.

```python
Hash        = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
RelPath     = Annotated[str, AfterValidator(normalize_rel_path)]   # §6.1
BranchName  = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9._-]{0,62}$")]
Surface     = Literal["fs", "db", "proc", "http", "secret", "budget", "commit", "llm"]

class StateDigest(FrozenModel):
    fs_root: Hash
    db_root: Hash
    http_root: Hash
    root: Hash                    # == H(fv.state.v1, fs_root ‖ db_root ‖ http_root)  [validated]

class ActionDigest(FrozenModel):
    kind: Literal["tool.call", "proc.exec", "fs.write", "fs.delete", "db.execute",
                  "http.request", "llm.call"]
    target: str                   # path | normalized argv | redacted URL | table | model id
    args_hash: Hash               # canonical args with secrets replaced by fingerprints

class Usage(FrozenModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    usd: str = "0"                # Decimal as string

class StepRecord(FrozenModel):
    seq: int                      # >= 1; strictly parent.seq + 1
    action: ActionDigest
    decisions: tuple[Hash, ...]   # PolicyDecision object ids, evaluation order
    fs_deltas: Hash               # DeltaSet object (FileDelta[])
    db_deltas: Hash               # DeltaSet object (DbDelta[])
    intents_added: tuple[Hash, ...]
    outcome: Literal["ok", "tool_error"]   # denied/failed steps never create Nodes
    usage: Usage

class Node(FrozenModel):
    v: Literal[1] = 1
    kind: Literal["root", "step"]          # "merge" reserved
    parents: tuple[Hash, ...]              # root: (); step: (parent,)
    state: StateDigest
    step: StepRecord | None                # None iff kind == "root"
    # id is computed: H(fv.node.v1, canon(self without id)), never supplied

class NodeMeta(MutableModel):              # sidecar, NOT hashed
    node_id: Hash; run_id: str; created_at: datetime; branch_at_creation: BranchName
    labels: list[str]; approvals: list[Hash]

class Branch(MutableModel):                # stored in refs/, updated by CAS on `generation`
    name: BranchName
    head: Hash
    fork_point: Hash                       # node this branch was created from
    baseline: Hash                         # root node of the live world it descends from
    generation: int                        # monotonically increasing; CAS guard
    status: Literal["active", "awaiting_approval", "halted", "committed",
                    "abandoned", "quarantined"]
    run_id: str | None

class FileDelta(FrozenModel):
    path: RelPath
    op: Literal["add", "modify", "delete", "mode"]   # rename = delete + add (display-only pairing)
    kind: Literal["file", "symlink"]
    before: Hash | None
    after: Hash | None
    before_mode: Literal[0o644, 0o755] | None        # only the exec bit is portable
    after_mode: Literal[0o644, 0o755] | None
    size_after: int | None
    binary: bool
    # unified diff text is NEVER stored; rendered on demand from blobs

class DbDelta(FrozenModel):
    db: str                                          # alias from policy
    table: str
    op: Literal["insert", "update", "delete", "ddl"]
    pk: dict[str, JsonScalar]                        # declared PK cols, or {"rowid": n}
    before: dict[str, EncodedValue] | None
    after: dict[str, EncodedValue] | None
    changed_cols: tuple[str, ...]                    # update only
    ddl: DdlChange | None                            # op == "ddl": create/drop table|index|view|trigger

class HttpIntent(FrozenModel):                       # id = H(fv.intent.v1, canon(self))
    seq: int                                         # per-lineage order of staging
    step_seq: int
    method: Literal["POST", "PUT", "PATCH", "DELETE"]
    url: str                                         # secret-free; bindings as {{fv:secret:NAME}}
    headers: tuple[tuple[str, str], ...]             # lowercased names, sorted; bindings as placeholders
    body: Hash | None                                # CAS blob
    media_type: str | None
    idempotency_key: str                             # derived: "fv-" + short(H(intent content))
    decision: Hash                                   # PolicyDecision that staged it
    synthetic: SyntheticResponse                     # what the agent saw during execution

class IntentStatus(MutableModel):                    # sidecar per intent
    intent_id: Hash
    state: Literal["staged", "approved", "denied", "flushing", "flushed", "failed", "discarded"]
    attempts: int; response_status: int | None; response_body: Hash | None; error: str | None

class PolicyDecision(FrozenModel):                   # id = H(fv.decision.v1, canon(self))
    surface: Surface
    action: Hash                                     # ActionDigest hash
    effect: Literal["allow", "stage", "deny", "require_approval"]
    rule_id: str                                     # e.g. "http.deny_hosts[2]", "builtin.path_escape"
    reason: str                                      # human-readable, secret-free
    findings: tuple[SecretFinding, ...]              # fingerprints only, never values
    policy_digest: Hash                              # hash of the normalized loaded policy

class SecretFinding(FrozenModel):
    rule_id: str; location: str                      # e.g. "http.header:authorization", "argv[3]"
    fingerprint: str                                 # "fp:" + short(H(secret)) — never the value
    encoding: Literal["raw", "base64", "url", "hex"]
```

### 4.1 DAG invariants

| ID | Invariant |
|---|---|
| I-01 | **Immutability.** An object, once written to the CAS, is never modified; `read(id)` re-hashes and MUST equal `id` (else `IntegrityError`, branch quarantined). |
| I-02 | **Parent closure.** A Node is written only after all `parents` exist. Acyclicity follows from hashing. |
| I-03 | **Determinism.** Same inputs ⇒ same bytes ⇒ same ids on every OS. No time, randomness, absolute paths, hostnames, or branch names inside hashed bodies. |
| I-04 | **State fidelity.** `Node.state` equals the digest recomputed by materializing that node (`forkvault verify`). |
| I-05 | **Delta fidelity.** `step.fs_deltas`/`db_deltas` equal `diff(parent.state, node.state)`; `intents_added` equals the suffix of the child's intent log over the parent's. |
| I-06 | **Monotonic seq.** `child.step.seq == parent.step.seq + 1` (root seq = 0). |
| I-07 | **Head integrity.** A branch head always references an existing Node; head updates are compare-and-swap on `generation` under the branch lock; a failed CAS aborts the step. |
| I-08 | **Single writer per branch**; any number of branches may run in parallel. |
| I-09 | **No live mutation before commit.** Only `core/commit.py` (via `fs/apply.py`, `DbAdapter.apply`, `egress/flush.py`) may write to the live world. Enforced by import-lint rules (ruff `TID251`) and an integration test that hashes the live world before/after every scenario. |
| I-10 | **No secret at rest outside the CAS.** Telemetry, decisions, refs, logs, index, and intent metadata contain only fingerprints. (CAS blobs of workspace files may contain secrets; `.forkvault/` is local-only and gitignored.) |
| I-11 | **Index is derived.** `index.sqlite` is a rebuildable cache; deleting it loses nothing. |

---

## 5. On-disk state (`.forkvault/`)

```
.forkvault/                          # state_dir (default under project root: same volume ⇒ reflink/hardlink viable)
├── VERSION                          # storage format version ("1")
├── objects/sha256/ab/cdef…          # blobs, trees, nodes, deltasets, intents, decisions, db snapshots
├── refs/branches/<name>.json        # Branch record (atomic write: temp + fsync + os.replace)
├── refs/baseline                    # node id of last known live state
├── branches/<name>/workspace/       # materialized FS sandbox (agent cwd)
├── branches/<name>/state.json       # mutable per-branch sidecars (intent statuses, approvals)
├── runs/<run_id>/run.json           # run config, policy digest, budget ledger
├── runs/<run_id>/events.jsonl       # append-only telemetry (source of truth for Cockpit)
├── journal/<commit_id>.json         # commit journal (§8)
├── cassettes/                       # GET record/replay index → objects
├── ca/                              # ephemeral TLS CA (0600; only if tls_intercept)
├── locks/                           # portable lock files (O_CREAT|O_EXCL + pid/host stamp)
├── approvals/                       # P3 — pending approval requests + answers (§20)
└── index.sqlite                     # derived query index (I-11)
```

Object writes: write to `objects/tmp/<random>`, fsync, `os.replace` into place; if the target
exists, discard the temp (idempotent). Objects are stored as **raw payload bytes** (no header); the
reader always supplies the expected tag and the store re-hashes `H(tag, payload)` on every read
(I-01), so a wrong-typed or corrupted object is an `IntegrityError`. Raw storage is what makes
read-only hardlinks into workspaces possible (I-12). Object files are made read-only after write.
Additional Phase 1 state: `meta/<node-hex>.json` (`NodeMeta` sidecars) and
`branches/<name>/statcache.json` (stat fast-path cache, §6.1). Declared database files and `state_dir` are excluded from
FS tracking (the DB surface owns DB files).

---

## 6. Surfaces

Every surface implements:

```python
class Surface(Protocol):                                      # core/surface.py
    name: Literal["fs", "db"]                                  # "http" joins in Phase 3
    def root_of(self, state: StateDigest) -> Hash: ...          # this surface's sub-root
    def ingest_live(self) -> Hash: ...                          # baseline capture (read-only)
    def materialize(self, branch: str, root: Hash) -> None: ... # fork / rollback target (incremental)
    def discard(self, branch: str) -> None: ...
    def begin_step(self, scope: StepScope) -> None: ...         # savepoint / tracker / queue cursor
    def collect(self, scope: StepScope) -> SurfaceResult: ...   # deltas + new sub-root + events
    def release(self, scope: StepScope) -> None: ...            # make step durable in branch
    def abort(self, scope: StepScope) -> None: ...              # revert branch to step start
    def recompute(self, branch: str) -> Hash: ...               # I-04: digest of the workspace
    def verify_objects(self, root: Hash) -> None: ...           # I-01: re-hash reachable objects
    def diff(self, a: Hash, b: Hash) -> DeltaSet: ...
    def prepare_commit(self, commit_id: str, base: Hash, head: Hash) -> PreparedSurface: ...
    def finalize_commit(self, prepared: PreparedSurface) -> None: ...
    def abort_commit(self, prepared: PreparedSurface) -> None: ...
    def recover(self, commit_id: str, base: Hash, head: Hash, *, redo: bool) -> None: ...
```

### 6.1 Filesystem

- **Path normalization (`fs/paths.py`)** — every path entering ForkVault becomes a `RelPath`:
  POSIX separators, NFC, relative to project root, no `.`/`..` segments after resolution, no
  drive letters/UNC/`\\?\`, no NTFS alternate data streams (`:`), no Windows reserved names
  (`CON`, `NUL`, `COM1`…), no trailing dot/space, length limits. Symlinks whose target resolves
  outside the root are rejected (`builtin.path_escape`); Windows directory junctions are rejected.
  Case-colliding paths (`A.txt` vs `a.txt`) are rejected on **every** volume (`FV-FS-002`) so a
  tree is always portable and decisions are identical across OSes. Pure string normalization lives
  in `core/relpath.py` (so models can validate `RelPath` without importing a surface package);
  filesystem-aware checks live in `fs/paths.py` / `core/fsutil.join_inside`.
- **Baseline ingest:** walk root honoring `project.include/exclude`; each file → CAS blob; build
  Trees; record a stat cache `(size, mtime_ns, inode/file-id)` for fast change detection.
- **Materialization ladder** (`workspace_strategy: auto`):
  1. **reflink** (true copy-on-write): Linux `FICLONE` ioctl (btrfs/xfs), macOS `clonefile` (APFS).
  2. **copy** (`shutil.copyfile`) — universal fallback, always correct.
  3. **hardlink** — ONLY for paths under `filesystem.readonly` with mode 0644, linked to a CAS blob
     marked read-only (falls back to copy if linking fails). **I-12: no writable workspace file may
     share an inode with a CAS object** (in-place writes would corrupt the store).
  An explicit `workspace_strategy: reflink` on a file system that cannot clone fails closed
  (`FV-FS-007`) instead of silently copying.
- **Change detection after a step:** stat fast path against the branch stat cache; hash only on
  mismatch. Cache entries are trusted only if their mtime is older than the cache stamp minus 2 s
  (git's "racy" rule), so same-size rewrites within one timestamp tick are always re-hashed; produces `FileDelta[]`; enforce `deny_write`/`allow_write` *post hoc* (a write to a
  denied path ⇒ step denied ⇒ `abort`).
- **Diffs:** `difflib.unified_diff` on demand from blobs; binary if NUL in first 8 KiB or not UTF-8.
- **Commit apply:** write `path.fvtmp-<commit>` next to target, fsync, `os.replace` (atomic per
  file); deletes last. Windows sharing violations retried with bounded backoff, then fail.

### 6.2 Database (SQLite; `DbAdapter` Protocol for Postgres)

```python
class DbAdapter(Protocol):
    def snapshot(self, alias: str) -> DbSnapshot: ...                 # baseline / checkpoint capture
    def open_branch(self, alias: str, snap: DbSnapshot, dest: Path) -> BranchDb: ...
    def savepoint(self, db: BranchDb, name: str) -> None: ...
    def rollback_to(self, db: BranchDb, name: str) -> None: ...
    def release(self, db: BranchDb, name: str) -> None: ...
    def digest(self, db: BranchDb, tables: Iterable[str] | None = None) -> DbDigest: ...
    def diff(self, a: DbSnapshot, b: DbSnapshot, tables: Iterable[str]) -> list[DbDelta]: ...
    def apply(self, live: str, deltas: Sequence[DbDelta], expect: DbDigest) -> PreparedDb: ...
```

**SQLite implementation:**
- Snapshots are **logical**, not file bytes: per table the schema SQL, stored column order, key
  columns, and all rows ordered by key (codec-encoded) form one `DbTable` object (decision §17.4:
  full snapshot per changed checkpoint; unchanged tables dedupe by hash). Digests are therefore
  identical across OSes and SQLite builds. Internal `sqlite_%` tables are excluded (AUTOINCREMENT
  counters re-derive from row ids on restore). Tables keyed by rowid that also declare a column
  named `rowid`/`_rowid_`/`oid` are rejected (`FV-DB-004`). Live databases are only ever opened
  `mode=ro` before commit.
- Branch DB = rebuilt from the logical snapshot into
  `branches/<b>/workspace/<declared relative path>` (atomic replace) so subprocesses find it where
  the app expects.
- In-process tools get a connection with `set_authorizer` and every step runs inside
  `SAVEPOINT fv_step_<seq>`; failure ⇒ `ROLLBACK TO` (if the savepoint was lost, the branch copy is
  rebuilt from the parent snapshot). The authorizer denies: reads and writes of `deny_tables`,
  writes to `readonly_tables`, DDL unless `allow_ddl`, `ATTACH`/`DETACH`, any user transaction
  control (`BEGIN`/`COMMIT`/`SAVEPOINT` — including the implicit `COMMIT` of
  `executescript`), and setting pragmas other than `foreign_keys`, `defer_foreign_keys`,
  `case_sensitive_like`. The first denial is sticky: the step is denied even if the tool swallows
  the `sqlite3.DatabaseError`.
- Subprocess writers: detected by file change (size/mtime/hash); touched tables computed by digest.
- Checkpoint: per touched table, compute `table_hash` (rows ordered by PK; `rowid` for rowid tables
  without an INTEGER PK); store a DB snapshot object only when the DB digest changed.
- Row diff: merge-join on PK of parent vs child snapshot → `DbDelta[]`; bounded by
  `max_rows_changed_per_step` (exceed ⇒ step denied).
- Value codec: INTEGER→int, TEXT→str, NULL→null, REAL→`{"$f": repr}`, BLOB→`{"$blob": hash}`.
- DDL v1: create/drop of table/index/view/trigger derived from `sqlite_master` diff. Altered
  definitions of existing tables ⇒ commit denied `FV-DB-003` unless `commit_strategy: replace`.
- Commit: `BEGIN IMMEDIATE` on live DB → re-check the plan against the current policy → drift
  check (touched tables' digest == baseline, and secondary schema unchanged; `full` compares the
  whole manifest) → `PRAGMA defer_foreign_keys=ON` → drop live triggers (so applying row deltas
  does not re-fire them) → DDL drops/creates → deletes, updates, inserts → indexes/views →
  recreate triggers from the head → verify touched tables now equal the head (else
  `IntegrityError`) → held open until §8 finalize. `commit_strategy: replace` is reserved; altered
  table definitions are always `FV-DB-003` in v1.

**Postgres (P5, optional):** branch = `CREATE DATABASE … TEMPLATE` or schema clone; same Protocol.

### 6.3 Outbound HTTP (`egress/`)

All traffic funnels to `EgressGate.decide(request) -> GateResult`. Two entry points:
- **In-process:** `ToolContext.http` is an `httpx.AsyncClient` with `ForkVaultTransport`
  (sees plaintext before TLS).
- **Subprocesses:** loopback asyncio-streams proxy on `127.0.0.1:<ephemeral>` (§19); child env gets
  `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY`; `NO_PROXY` cleared. HTTPS `CONNECT`: with
  `tls_intercept: false`, only host-level gating (mutating-ness unknown ⇒ only hosts in
  `http.opaque_tunnel_hosts` may tunnel); with `tls_intercept: true`, terminate TLS with a per-run
  ephemeral CA injected via `SSL_CERT_FILE`, `REQUESTS_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS` — never
  installed in the system trust store.

Gate algorithm (ordered, first terminal verdict wins):
1. Secret scan URL, headers, body (§10). Finding ⇒ `deny` (+ `secret.detected`).
2. Host: `deny_hosts` ⇒ deny; not in `allow_hosts` and `default: deny` ⇒ deny.
3. Method **GET/HEAD/OPTIONS** ⇒ `read_mode`: `passthrough` (forward, optional record),
   `record` (forward + store in cassette), `replay` (serve from cassette; miss ⇒ deny `FV-HTTP-004`),
   `deny`.
4. Method **POST/PUT/PATCH/DELETE** ⇒ approval rules may mark `require_approval`; otherwise
   `stage`: build `HttpIntent`, append to the branch intent log, return a **synthetic response**
   (first matching `synthetic_responses` rule, else `default_status`), always with headers
   `X-ForkVault-Staged: true` and `X-ForkVault-Intent: <short id>`. Nothing is sent.
5. Budget: each staged intent counts toward `max_http_intents`.

---

## 7. Transactional step lifecycle

```
            ┌──────────────────────────── next step ─────────────────────────────┐
            ▼                                                                    │
  START ──► INTERCEPT ──► STAGE ──► CHECKPOINT ──► (idle at head) ──► FORK ──────┤
    │           │            │            │                         ROLLBACK ────┘
    │           │            │            │                         ATOMIC_COMMIT ─► COMMITTED | COMMIT_FAILED | COMMIT_PARTIAL
    └─► DENIED ◄┴─► AWAITING_APPROVAL      └─► (CAS fail) ─► STEP_ABORTED
                          │       └─(rejected/timeout)─► DENIED
                          └─(approved)─► STAGE
  STAGE ─(tool error)─► CHECKPOINT with outcome=tool_error (state kept, agent informed)
  STAGE ─(policy violation detected post-exec / exception)─► STEP_ABORTED (surface.abort; no Node)
```

| Phase | Entry condition | Work | Exit / failure semantics | Events |
|---|---|---|---|---|
| **START** | branch `active`, lock held | Allocate `seq = head.seq+1`; budget pre-check (steps, wall time, estimated USD); each surface `begin_step` (FS tracker, DB `SAVEPOINT`, intent cursor) | Budget fail ⇒ `budget.exceeded`, branch `halted`, no Node | `step.started` |
| **INTERCEPT** | Action envelope built by an adapter | Normalize (paths/argv/URL) → secret scan → `policy.engine.evaluate` → `PolicyDecision`s | `deny` ⇒ DENIED (surfaces abort, agent receives a structured denial). `require_approval` ⇒ AWAITING_APPROVAL via `ApprovalBroker` (CLI / Cockpit / auto-deny in CI / scripted in tests) | `action.intercepted`, `policy.decided`, `secret.detected`, `approval.requested/resolved` |
| **STAGE** | all decisions allow/stage | Execute in sandbox: FS in workspace, DB on branch copy, mutating HTTP → intents + synthetic responses, reads per `read_mode`; then `collect` from each surface; post-hoc checks (deny_write, rows limit, file size) | Post-hoc violation or exception ⇒ STEP_ABORTED: every surface `abort`s (DB `ROLLBACK TO`, FS restore from parent tree, intents truncated to cursor) | `fs.delta`, `db.delta`, `http.intent.staged`, `http.read`, `proc.exited` |
| **CHECKPOINT** | surfaces collected | Ingest blobs, write DeltaSets/Decisions/Intents, compute `StateDigest`, write `Node`, CAS head (`generation+1`), `release` (RELEASE SAVEPOINT), reconcile budget | CAS failure ⇒ STEP_ABORTED; integrity error ⇒ branch `quarantined` | `checkpoint.created`, `budget.updated` |
| **FORK** | any node | New Branch(`fork_point=node`); materialize FS/DB; intent log = node's log | Name collision ⇒ `FV-BR-001` | `branch.forked` |
| **ROLLBACK** | target is an ancestor of head | Head := target (CAS); rematerialize incrementally (only differing paths/tables); intents after target become `discarded` | Live world never touched | `branch.rolled_back` |
| **ATOMIC_COMMIT** | branch `active|halted`, approvals satisfied | §8 protocol | §8 | `commit.*` |

Denied and aborted steps produce **no Node** but are fully recorded in telemetry. A tool's own
error (e.g. failing test command) is not a policy failure: it checkpoints with `outcome=tool_error`
so the agent can observe and recover.

---

## 8. Atomic commit protocol (Last-Resource commit)

True atomicity across a filesystem, a database, and remote HTTP is impossible: remote effects
cannot be undone. ForkVault uses the **Last-Resource Commit** pattern: the local, recoverable
resources are fully *prepared* first; the non-transactional resource (HTTP) runs last and its
outcome decides whether local changes finalize.

```
PLAN ─► PREPARE ─► [approval] ─► FLUSH_HTTP ─► FINALIZE_LOCAL ─► COMMITTED
   any failure before FLUSH_HTTP ─► ABORT (live world unchanged)          ─► COMMIT_FAILED
   HTTP failure at intent k (k>0 already flushed) ─► ABORT_LOCAL        ─► COMMIT_PARTIAL
```

1. **PLAN** — compute `CommitPlan` = `diff(baseline, head)` for every surface + ordered intents.
   Re-evaluate the full plan against the *current* policy (policy may have changed mid-run).
2. **PREPARE** — write `journal/<commit_id>.json` (`state=PREPARED`, plan ids, fsync).
   - Drift check (`commit.drift_check`: `touched` (default) | `full`): live files/tables touched by
     the plan MUST still equal the baseline; else `drift.detected`, `FV-COMMIT-001`, abort.
   - FS: write all temp files next to targets (verify hashes). DB: open `BEGIN IMMEDIATE`, apply
     deltas, keep transaction open (configurable `db_lock_during_flush`).
3. **APPROVAL** — `commit.require_approval` and any intent rules requiring approval.
4. **FLUSH_HTTP** — for each intent in `seq` order: resolve secret bindings (real values are
   injected only here, only for bound hosts), send with `Idempotency-Key`, journal each result.
   `stop_on_error: true` ⇒ first failure halts the flush.
5. **FINALIZE_LOCAL** — DB `COMMIT`, then `os.replace` each FS temp, then deletes; journal `DONE`;
   `refs/baseline := head`; branch `committed`; sibling branches keep their old baseline (their
   later commits will drift-check against the new live world).
6. **Outcomes:** `COMMITTED`; `COMMIT_FAILED` (nothing external happened, live world unchanged);
   `COMMIT_PARTIAL` (intents `0..k-1` flushed and irreversible, local changes rolled back,
   remaining intents left `approved` for a human decision: retry / finalize local / abandon).

**Atomicity statement:** with 0 or 1 intents the commit is all-or-nothing. With N>1 intents it is
ordered, idempotency-keyed, and partial outcomes are explicit — never silent.
**Crash recovery (`forkvault recover`):** `PREPARED` ⇒ abort (SQLite rolls back the open txn; temps
deleted). `FLUSHING` ⇒ `COMMIT_PARTIAL` (human decides). `FINALIZING` ⇒ redo: converge live world to
the head state (idempotent: compare hashes, replace what differs, re-apply DB deltas if digest ≠ target).

---

## 9. Policy: `forkvault.yaml` schema

Loaded into `policy.schema.Policy` (pydantic, `extra="forbid"` — unknown keys are errors).
The normalized policy is hashed → `policy_digest`, recorded on every decision and run.

**Evaluation precedence (all surfaces):** `deny` > `require_approval` > `allow`/`stage` >
`default`. Built-in rules (path escape, secret findings, budget) are evaluated first and cannot
be overridden by `allow`.

```yaml
version: 1                                   # required; schema version
project:
  root: "."                                  # project root (relative to this file)
  state_dir: ".forkvault"                    # must be on the same volume for reflink/hardlink
  include: ["**"]                            # gitignore-style globs (pathspec)
  exclude: [".git/**", ".forkvault/**", ".venv/**", "node_modules/**"]
filesystem:
  workspace_strategy: auto                   # auto | reflink | copy
  allow_write: ["**"]                        # globs; writes outside ⇒ deny
  deny_write: []                             # beats allow_write
  deny_read: []                              # enforced for ToolContext reads; files still exist in workspace
  readonly: []                               # hardlink-eligible, write ⇒ deny
  max_file_bytes: 10485760
commands:
  default: deny                              # deny | allow  (for unmatched argv)
  allow_shell: false                         # shell=True / "sh -c" / "cmd /c" / "powershell -Command"
  timeout_seconds: 300
  allow: [{pattern: <regex>, reason: <str>}]
  deny: [{pattern: <regex>, reason: <str>}]
  require_approval: [{pattern: <regex>, reason: <str>}]
  env:
    passthrough: [PATH, ...]                 # all other vars dropped
    scrub_secrets: true                      # secret-looking values → canaries (§10)
databases:
  - alias: <name>
    adapter: sqlite                          # sqlite | postgres (P5)
    path: <relpath>                          # sqlite; DSN env-var name for postgres
    allow_ddl: false
    deny_tables: []
    readonly_tables: []
    max_rows_changed_per_step: 10000
    commit_strategy: rows                    # rows | replace
http:
  proxy: {bind: "127.0.0.1", port: 0}        # 0 = ephemeral; non-loopback bind is rejected
  tls_intercept: false
  default: deny                              # unmatched host
  allow_hosts: ["api.example.com", "*.example.org"]
  deny_hosts: []
  opaque_tunnel_hosts: []                    # CONNECT without inspection (host-level only)
  read_mode: passthrough                     # passthrough | record | replay | deny
  mutating:
    methods: [POST, PUT, PATCH, DELETE]
    mode: stage                              # stage | deny
    default_status: 202
    synthetic_responses:
      - match: {host: <glob>, method: <M>, path: <glob>}
        status: <int>
        headers: {<k>: <v>}
        body: <json>
  flush:
    stop_on_error: true
    idempotency_header: Idempotency-Key
    timeout_seconds: 30
secrets:
  scan: {env: true, argv: true, tool_args: true, http: true, file_writes: warn}  # block|warn|off
  sources: [".env", ".env.*"]                # files whose values become "known secrets"
  env_name_patterns: [<regex>]               # env var names treated as secret-bearing
  rules: [{id: <str>, pattern: <regex>, severity: high|medium}]
  entropy: {enabled: true, min_length: 24, threshold: 4.0}
  allowlist: [<regex>]                       # e.g. test fixtures
  on_detect: block                           # block | redact | warn
  bindings:                                  # agent sees placeholder; real value injected at flush/forward
    - name: <ENV_VAR>
      hosts: [<host>]
      inject: {header: Authorization, format: "Bearer {value}"}
approvals:
  mode: interactive                          # interactive | auto_deny | auto_approve (refused unless FORKVAULT_TEST=1)
  timeout_seconds: 600
  required_for:
    - {surface: http, methods: [DELETE]}
    - {surface: db, ops: [ddl]}
    - {surface: proc, pattern: <regex>}
budget:
  max_steps: 200
  max_usd: "5.00"                            # decimal string
  max_input_tokens: 2000000
  max_output_tokens: 200000
  max_http_intents: 50
  max_wall_seconds: 3600
  on_exceed: halt                            # halt (branch preserved, no further steps)
  pricing_usd_per_mtok:                      # unknown model ⇒ llm.call denied (cannot enforce cap)
    <model-id>: {input: "<dec>", output: "<dec>", cache_read: "<dec>"?,
                 long_context_threshold_tokens: <int>?, long_input: "<dec>"?, long_output: "<dec>"?}
commit:
  require_approval: true
  drift_check: touched                       # touched | full
  db_lock_during_flush: true
telemetry:
  jsonl: true
  level: info                                # debug | info | warn
```

**Matching semantics:** path globs are gitignore-style on `RelPath`s (case-insensitive on
Windows/macOS volumes). Command patterns are Python `re.search` against a **normalized argv
string**: argv[0] reduced to its basename without extension (`C:\…\python.exe` → `python`), args
joined by single spaces. Host patterns: exact or leading `*.` wildcard (does not match the apex).
Command regexes are defense in depth, not containment (an allowed interpreter can do anything
inside the workspace — which is why the workspace exists).

---

## 10. Secret Shield

- **Known secret set** (exact values): values of env vars matching `env_name_patterns`, values
  parsed from `secrets.sources` files, and all binding values. Matched via a literal multi-pattern
  search over raw text **and** its URL-encoded, base64, and hex encodings.
- **Pattern rules:** built-in set (Anthropic `sk-ant-`, AWS `AKIA/ASIA`, GitHub `ghp_/gho_/github_pat_`,
  Slack `xox?-`, Stripe `sk_live_/rk_live_`, Google `AIza`, PEM private keys, JWTs, bearer tokens)
  + user `rules`; plus Shannon-entropy heuristic for long tokens in assignment/header contexts.
  Inside a URL (after `scheme://` or `//host:port`), host labels and path segments are scored
  one by one, not as one token (§22).
- **Scan points:** subprocess env + argv (pre-spawn), tool-call args (INTERCEPT), HTTP URL/headers/
  body (gate), file writes (post-STAGE, default `warn`).
- **Canaries:** when `scrub_secrets`, each secret env var given to a subprocess is replaced by a
  unique, deterministic-per-run canary `fvcanary_<short hash>`. A canary observed on any egress
  path is a confirmed exfiltration attempt ⇒ `critical` alert, step denied.
- **Bindings:** legitimate credential use without exposure — the agent uses `{{fv:secret:NAME}}`
  (or the canary); the gate substitutes the real value only when forwarding to a host in
  `bindings[].hosts` (GET passthrough) or at commit flush (mutating). Any other host ⇒ block.
- **Redaction (I-10):** findings carry `fingerprint = "fp:" + short(H(value))` only.

---

## 11. Budget Gate

- Ledger per run (`runs/<id>/run.json`), all money as `Decimal`, quantized to 1e-6 USD.
- **Pre-check** before every `llm.call`: `spent + cost(est_input_tokens, max_tokens)` ≤ `max_usd`
  and token caps; worst case is charged against the pre-check (output = full `max_tokens`).
- **Reconcile** after the call with actual `usage`, priced by the **model reported in the response**
  (handles server-side fallbacks). Long-context tiers apply when input exceeds the threshold.
- Steps, wall time, and staged intents are checked at START / gate time.
- Exceeding any cap ⇒ `budget.exceeded`, branch `halted`. Halted branches can still be inspected,
  forked, rolled back, or committed by a human — the budget stops the *agent*, not the operator.

---

## 12. Telemetry event schema (`forkvault.event/v1`)

Single source of truth: pydantic models in `telemetry/events.py`; JSON Schema exported to
`docs/events.schema.json` (Phase 4, §21) for TypeScript codegen in `cockpit/src/api/generated/`. Transport: append-only JSONL
(`runs/<run_id>/events.jsonl`) → in-process bus → WebSocket fan-out (Phase 4) with REST backfill
by `after_seq`. Versioning: additive-only within `v1`; consumers MUST ignore unknown fields and
unknown `type`s.

### 12.1 Envelope

```json
{
  "schema": "forkvault.event/v1",
  "event_id": "evt_3f9a1c0b7d2e4a6b8c1d",
  "seq": 42,
  "ts": "2026-12-19T13:12:00.123Z",
  "run_id": "run_9b2c4e1f0a3d5c7e9f1a",
  "branch": "main",
  "step_seq": 7,
  "node_id": "sha256:…",
  "type": "policy.decided",
  "severity": "info",
  "data": {}
}
```

| Field | Type | Rules |
|---|---|---|
| `schema` | const | `"forkvault.event/v1"` |
| `event_id` | string | `"evt_" + 20 hex of H(fv.event.v1, run_id ‖ seq)` — deterministic |
| `seq` | int | Strictly increasing per run, gap-free, starts at 1 |
| `ts` | string | RFC 3339 UTC, millisecond precision, from injected `Clock` |
| `run_id` | string | `"run_" + 20 hex`; derived from seed in tests |
| `branch` | string \| null | |
| `step_seq` | int \| null | |
| `node_id` | Hash \| null | Set on events tied to a checkpoint |
| `type` | string | Catalog below |
| `severity` | enum | `debug` \| `info` \| `warn` \| `critical` |
| `data` | object | Type-specific; never contains raw secrets (I-10) |

### 12.2 Event catalog

| `type` | Phase | `data` |
|---|---|---|
| `run.started` | 1 | `policy_digest, baseline_node, budget{...caps}, agent{kind, model?}` |
| `run.finished` | 1 | `status: completed\|halted\|failed, totals{steps, usd, input_tokens, output_tokens}` |
| `step.started` | 1 | `action{kind, target}` |
| `action.intercepted` | 1 | `action: ActionDigest, adapter: tool\|proc\|http\|mcp\|agent` |
| `policy.decided` | 1 | `decision: PolicyDecision (+ decision_id)` |
| `step.denied` | 1 | `decision_id, code, reason` |
| `step.aborted` | 1 | `code, reason, surfaces_reverted[]` |
| `fs.delta` | 1 | `deltas: FileDelta[], truncated: bool` (≤ 500 entries inline) |
| `checkpoint.created` | 1 | `parents[], state: StateDigest, counts{fs, db, intents}, outcome` |
| `branch.forked` | 1 | `from_node, new_branch` |
| `branch.rolled_back` | 1 | `from_node, to_node, discarded_intents[]` |
| `branch.status_changed` | 1 | `from, to, reason` |
| `db.delta` | 2 | `db, deltas: DbDelta[], truncated, tables_touched[]` |
| `proc.started` / `proc.exited` | 2 | `argv_normalized, cwd_rel` / `exit_code, duration_ms, stdout_blob?, stderr_blob?, timed_out, truncated` |
| `secret.detected` | 2/3 | `surface, finding: SecretFinding, action_taken: block\|redact\|warn, canary: bool` |
| `http.read` | 2 | `method, url, mode, status, cassette_hit` |
| `http.intent.staged` | 2 | `intent_id, intent: HttpIntent, synthetic_status` |
| `approval.requested` / `approval.resolved` | 2 | `approval_id, subject, decision_id, rule_id` / `approval_id, approved, by, reason` |
| `budget.updated` | 2 | `spent{usd, input_tokens, output_tokens, steps, intents}, remaining{...}` |
| `budget.exceeded` | 2 | `cap, limit, attempted` |
| `drift.detected` | 3 | `surface, paths_or_tables[]` |
| `commit.prepared` | 1–3 | `commit_id, plan{fs, db, intents}` |
| `commit.intent_flushed` | 2 | `commit_id, intent_id, status, attempt, ok` |
| `commit.completed` / `commit.failed` / `commit.partial` | 1–3 | `commit_id, new_baseline?` / `code, reason` / `flushed[], pending[]` (critical) |
| `integrity.violation` | 1 | `object_id, expected, actual` (critical) |

---

## 13. Integration adapters (protocol-agnostic)

- **Python tools:** `@vault.tool` wraps a function; it receives a `ToolContext` exposing
  `ctx.path(rel)`, `ctx.read/write`, `ctx.db(alias)` (authorized branch connection),
  `ctx.http` (gated `httpx.AsyncClient`), `ctx.run(argv)` (gated subprocess). In-process tools
  MUST use `ctx` APIs (no `os.chdir`: it is process-global and breaks parallel branches).
- **Subprocess/CLI:** `vault.run(argv)` — cwd = branch workspace, scrubbed env, proxy vars,
  timeout, output captured to CAS. Unmodified third-party CLIs work this way.
- **HTTP clients:** gated `httpx` transport in-process; proxy env for subprocesses.
- **MCP (optional, P3):** `adapters/mcp.py`. `McpToolBridge` turns each MCP tool call into a
  step, and `serve_tools` exposes `@vault_tool` functions over MCP. It depends on core; core never
  depends on it, and `mcp` is imported lazily (§20).
- **Agents:** `agents/scripted.py` replays a deterministic list of actions (all offline tests).
  `agents/anthropic_agent.py` (P5) — manual tool-use loop so every `tool_use` passes through
  INTERCEPT. API constraints for Phase 5:
  - Models: `claude-opus-5-5` (default), `claude-sonnet-5-5`, `claude-haiku-5-5`.
  - Thinking is adaptive / always on: omit `thinking` or send `{"type": "adaptive"}`. **Never** send
    `{"type": "disabled"}`, `budget_tokens`, `temperature`, `top_p`, `top_k`, or forced
    `tool_choice` (`any`/`tool`) — use `auto` + `strict: true` tools. Depth via
    `output_config.effort` set explicitly (Opus 5.5 defaults to `medium`). No assistant prefill.
  - Parse `response.content` by `block.type` (`text`, `thinking`, `tool_use`, …); ignore unknown
    types; append the full `response.content` (thinking blocks unchanged) back to history.
  - Check `stop_reason` before acting (`tool_use`, `end_turn`, `max_tokens`, `refusal`, `pause_turn`).
    Server-side refusal fallbacks enabled by default; budget reconciles on the response's model.
  - Stream when `max_tokens` is large; tool inputs parsed with `json.loads` and schema-validated.
  - Implementation notes: §22.

---

## 14. Cross-platform matrix

| Concern | Linux | macOS | Windows |
|---|---|---|---|
| CoW clone | `FICLONE` (btrfs, xfs) | `clonefile` (APFS) | copy (ReFS block clone: future) |
| Atomic replace | `os.replace` | `os.replace` | `os.replace` + retry on sharing violation |
| Exec bit | tracked | tracked | preserved from baseline, not inferred |
| Symlinks | supported | supported | recorded; materialized if privilege allows, else `FV-FS-006` |
| Locks | `O_EXCL` lockfile | same | same |
| Case sensitivity | sensitive | usually insensitive | insensitive — collision check |
| Long paths | — | — | `\\?\` prefix internally |
| Proxy env honored by | curl, git, pip, npm, requests, httpx | same | same (+ WinHTTP apps: not covered) |

CI runs the full offline suite on `ubuntu-latest`, `macos-latest`, `windows-latest` × Python 3.12, 3.13
(`.github/workflows/ci.yml`, §22).

---

## 15. Error model

Base `ForkVaultError(code: str, message: str, context: dict)`; codes are stable API.

| Class | Code prefix | Examples |
|---|---|---|
| `ConfigError` | `FV-CFG` | 001 generic, 002 schema violation (unknown key, invalid regex, non-loopback bind), 003 unparseable YAML, 004 already initialized, 005 not initialized |
| `PolicyDeniedError` | `FV-POL` | rule matched deny / default deny |
| `PathEscapeError` (⊂ PolicyDenied) | `FV-FS` | 001 `..`/ADS/reserved/symlink escape, 002 case collision |
| `FsError` | `FV-FS` | 005 generic, 006 symlink not creatable, 007 reflink unavailable, 008 replace failed |
| `SecretLeakBlockedError` (⊂ PolicyDenied) | `FV-SEC` | 001 secret finding (args, env, egress), 002 canary observed on egress (critical) |
| `BudgetExceededError` (⊂ PolicyDenied) | `FV-BUD` | 001 any cap, 002 unknown model price |
| `ApprovalRequiredError` / `ApprovalRejectedError` | `FV-APR` | 001 required, no broker / 002 rejected, timed out, non-interactive |
| `DbError` | `FV-DB` | 000 generic, 003 altered table, 004 rowid column clash, 005 unknown alias |
| `DbDeniedError` (⊂ PolicyDenied) | `FV-DB` | 001 row limit, 002 authorizer denial / table rules |
| `EgressError` | `FV-HTTP` | 001 malformed request / bad base URL, 002 body too large, 003 upstream unreachable, 004 replay miss, 005 flush failed with 0 sends, 006 unresolved binding placeholder, 007 proxy failed to start |
| `DriftDetectedError` | `FV-COMMIT-001` | live world changed since baseline |
| `CommitPartialError` | `FV-COMMIT-002` | partial flush (carries flushed/pending ids) |
| `CommitFailedError` | `FV-COMMIT-003` | illegal journal transition, foreign prepared handle |
| `IntegrityError` | `FV-INT` | 001 hash mismatch → branch quarantined, 002 object missing, 003 canonicalization |
| `ConcurrencyError` | `FV-BR` | 001 branch exists, 002 lock held, 003 CAS generation mismatch |
| `BranchNotFoundError` / `InvalidTargetError` / `BranchStateError` | `FV-BR` | 004 / 005 bad ref or name / 006 status forbids the operation |
| `ParallelBranchError` | `FV-BR-007` | one or more branches of a parallel run failed (`context.failed`: branch → code) |
| `ApprovalNotFoundError` | `FV-APR-003` | no pending approval with this id (unknown, answered, or withdrawn) |
| *(HTTP transport only)* | `FV-API-<status>` | 401 bad/missing token, 403 bad Origin, 404 unknown route, 422 invalid request, 503 no vault |

Class names carry an `Error` suffix (ruff `N818`); the codes, not the class names, are stable API.

Agent-facing errors are returned as structured tool results (`{"forkvault_error": code, reason}`),
never as raw tracebacks.

---

## 16. Cockpit API (built in Phase 3; contract in `docs/openapi.json`)

The server binds loopback only (`127.0.0.1`, `::1`, `localhost`; anything else is `FV-CFG-002`).
`forkvault serve` prints a random bearer token per launch (`--token` / `FORKVAULT_TOKEN` override)
and, when `cockpit/dist/` exists, a launch URL `http://127.0.0.1:<port>/#token=<token>` (§21).
Every route except `GET /api/health` needs `Authorization: Bearer <token>`. Any request that
carries an `Origin` header must come from the allow-list: Vite dev (`localhost:5173`,
`127.0.0.1:5173`) and the server's own origin. CORS allows the same origins, but protection does
not rely on CORS.

| Route | Purpose |
|---|---|
| `GET /api/health` | liveness + API version (public) |
| `GET /api/status` | project name (never an absolute path), run id, baseline, active branch, branches, policy summary, budget ledger, pending approvals |
| `GET /api/dag` | `DagView`: branches (with alert counts), nodes (`NodeSummary`), parent edges |
| `GET /api/nodes/{ref}` | the node, its decisions, file/row deltas, intents added, index summary |
| `GET /api/diff?from_id=&to_id=&patch=` | `Comparison` (§20) + optional unified patch per file |
| `GET /api/approvals`, `POST /api/approvals/{id}` | pending approvals; `{approved, reason, by}` resolves one |
| `POST /api/branches/fork` | `{name, from_ref}` → `201 Branch` |
| `POST /api/branches/{name}/rollback` / `commit` / `recover` | `{target}` / `{approved}` / no body |
| `WS /ws/telemetry?token=&run_id=&after_seq=` | recent history, then live `forkvault.event/v1` frames (close 4401 bad token, 4403 bad origin) |

Errors are always `{"error": {"code", "message"}}`. The HTTP status follows the error class:
not found (`FV-BR-004`, `FV-INT-002`, `FV-APR-003`) is 404; bad ref or config is 400; policy and
approval denials are 403; integrity is 500; egress is 502; concurrency, branch state, drift,
commit failure or partial, and DB errors are 409.

---

## 17. Decisions (locked in Phase 1)

1. **License:** Apache-2.0 (`pyproject.toml` `license = "Apache-2.0"`).
2. **Unmatched commands:** `commands.default: deny` (fail closed).
3. **Drift check:** `commit.drift_check: touched` by default (only files/tables the plan touches
   must equal the baseline; unrelated live edits are allowed). `full` remains available.
4. **DB checkpoints:** full logical snapshot per changed checkpoint (unchanged tables dedupe by
   hash); page-level dedup is future work.
5. **HTTPS interception:** deferred post-v1. v1 ships the local HTTP staging proxy + base-URL
   rewriting; `CONNECT` is host-gated only. `http.tls_intercept` accepts only `false` until then
   (`true` is a `ConfigError`); the `[tls]` extra and ephemeral-CA design in §6.3 are future work.

---

## 18. Phase 1 implementation notes (normative where they refine earlier sections)

- **Scope.** By request, the SQLite surface (§6.2) was delivered in Phase 1 together with the FS
  surface, so checkpoints, rollback, fork, and commit already cover FS + DB. Not yet built:
  `core/index.py` (I-11 held trivially: there was no index; built in Phase 3, §20). `proc/`, `egress/`, `shield/`, and
  `agents/scripted.py` arrived in Phase 2 (§19).
- **Wiring.** `forkvault/runtime.py` builds `Services` + surfaces; `core` reaches surfaces only via
  the `Surface` protocol. `ToolContext` lives in `core/context.py` (re-exported by
  `adapters/tools.py`); `ctx.db(alias)` reaches the DB surface through a `DbConnectionProvider`
  protocol.
- **INTERCEPT in Phase 1** (superseded by §19 for proc/http/llm/approvals). `tool.call`/`db.execute` are allowed (enforcement is per surface
  operation); `fs.write`/`fs.delete` use path policy; `proc.exec` uses command policy (no spawning
  until Phase 2); `http.request`/`llm.call` are denied until their phases. `require_approval`
  verdicts are denied (`FV-APR-001`) until the `ApprovalBroker` exists (fail closed).
- **Tool errors.** An ordinary exception raised by a tool is captured (never hidden) into
  `{"tool_error": <type>, "message": <str>}` returned to the caller; telemetry records only the
  outcome. ForkVault errors and non-`Exception` signals propagate. Policy denials raised by `ctx`
  or detected post hoc abort the step (no Node).
- **Path policy matching.** Deny-type globs (`deny_write`, `deny_read`, `readonly`) match
  case-insensitively on every OS; `allow_write` matches case-sensitively on every OS. Decisions are
  thus identical across platforms (I-03) and a deny cannot be bypassed by case.
- **Commit.** PREPARE order: FS (drift check, temps) then DB (open transaction); FINALIZE order: DB
  `COMMIT` then FS replaces. Failures before FINALIZE raise the typed error (e.g.
  `DriftDetectedError`), journal `ABORTED`, live world unchanged (= `COMMIT_FAILED`). Recovery:
  `PREPARED` ⇒ abort; `FINALIZING` ⇒ idempotent redo (per path / per touched table: equal to head
  ⇒ skip, equal to base ⇒ apply, else `DriftDetectedError`); `FLUSHING` ⇒ `PARTIAL`.
- **Baselines.** A fork's baseline is the current live baseline (`refs/baseline`) when that node is
  an ancestor of the fork point; otherwise the source branch's baseline (or the DAG root).
- **Budget.** Costs are quantized to 1e-6 USD rounding **up** (`ROUND_CEILING`) so spend is never
  under-counted.
- **Policy loading.** Duplicate YAML keys are rejected; money values must be decimal strings.
- **Integrity.** Any `IntegrityError` during a branch operation emits `integrity.violation`
  (critical) and sets the branch `quarantined`; quarantined branches refuse steps, rollbacks, and
  commits. Nothing is auto-repaired.

---

## 19. Phase 2 implementation notes (normative where they refine earlier sections)

- **Scope.** Phase 2 delivered the subprocess surface (`proc/`), the Secret Shield (`shield/`),
  and, pulled forward from Phase 3, the egress engine (`egress/`): gate, loopback proxy,
  in-process transport, GET passthrough/record/replay, intent staging, and commit-time flush with
  partial-commit recovery. The approval broker and budget ledger are also wired into `runtime.py`.
  HTTPS interception stays deferred (§17.5). The Phase 3 gate items that are already covered by
  tests are the intent flush ordering and idempotency keys, replay miss ⇒ deny, encoded-secret
  blocking, COMMIT_FAILED/PARTIAL, and proxy/transport decision parity.
- **Lifecycle split.** `core/lifecycle.py` keeps START/INTERCEPT/STAGE. `core/intercept.py` builds
  subjects, policy verdicts, and the argument secret scan. `core/step_commit.py` is CHECKPOINT
  (state digest including `http_root`, LLM usage reconcile, deferred events, `budget.updated`).
  `core` reaches `proc`/`egress` only through the `core/exchange.py` protocols (`Providers` on the
  `ToolContext`); `runtime.py` injects the implementations.
- **Sticky denial.** Any denial raised inside a step (proxy, gate, runner, budget) is recorded on
  the `StepScope` (first one wins). The step is denied even if the tool or child process swallows
  the 403, so a denied step never creates a Node. Events produced inside a step are deferred and
  emitted only when the step checkpoints.
- **Intent log and status.** `StateDigest.http_root` is the id of an `fv.intentlog.v1` object
  (per branch, content-addressed, so fork and rollback come for free). Flush status is mutable and
  so is **not** hashed. It lives in a global sidecar, `.forkvault/intents.json`
  (`staged | discarded | approved | flushed`), keyed by intent id. Rollback marks the discarded
  suffix `discarded` and emits it in `branch.rolled_back.discarded_intents`. `verify` checks that
  every intent in a log is present and hashes correctly.
- **Commit with intents.** PREPARE (FS, DB) → `FLUSHING` (one journal write per send, in intent
  order, with `Idempotency-Key: fv-<hash of intent content>` and bound-host injection) →
  `FINALIZING` → `DONE`. If the first send fails, nothing was sent: the journal goes
  `FLUSHING → ABORTED`, surfaces roll back, and the error is `EgressError FV-HTTP-005`
  (= `COMMIT_FAILED`, live world unchanged). If send *k > 0* fails, FS/DB are finalized (the
  flushed intents may depend on them), the journal goes `PARTIAL`, `commit.partial` is emitted as
  `critical`, and `CommitPartialError` carries `flushed[]`/`pending[]`. Retrying the commit flushes
  only the pending intents. `recover()` in `FLUSHING` redoes FS/DB idempotently, records the sends
  the journal shows as flushed, and ends `PARTIAL`.
- **Proxy.** It is implemented with asyncio streams (`egress/proxy.py` + `wire.py`), not aiohttp.
  aiohttp is used only by the test mock upstream. It listens on `127.0.0.1:<ephemeral>` and runs in
  a background thread started on first use. Each step gets a routing token: in proxy mode the
  child's `HTTP_PROXY` carries it as `http://fv:<token>@127.0.0.1:<port>`. In base-URL mode
  (`--base-url NAME=URL` / `ctx.run(..., base_urls=...)`), `NAME` is set to
  `http://127.0.0.1:<port>/__fv/<token>/<scheme>/<host>/<path>`. A base-URL request that arrives in
  absolute form (the client also honours `HTTP_PROXY`) is unwrapped to the same route. Requests
  without a live token get a 407 or 403 and are never forwarded. `NO_PROXY` is set to empty in the
  child env, and lowercase `*_proxy` variants are set on POSIX. Bodies are capped (`MAX_BODY`,
  413).
- **Base-URL overrides are per call, not YAML.** Adding a key to the policy schema changes the
  `fv.policy.v1` default digest (a golden vector), so overrides are an API/CLI argument.
- **Secrets on egress.** A canary (`fvcanary_` + 12 hex of `H(["fv-canary", run_id, name])`) is
  blocked with `FV-SEC-002` (critical) unless the request targets a host bound to that secret. In
  that case the canary becomes the placeholder `{{fv:secret:NAME}}`: a staged intent stores the
  placeholder, never the value, and the real value is injected only when forwarding a GET or at
  flush. A placeholder addressed to an unbound host is blocked (`FV-SEC-001`). Raw secrets
  (literal or URL/base64/hex encoded) follow `secrets.on_detect`. On egress, `warn` behaves like
  `redact`, because forwarding a secret with only a warning would violate I-10.
- **Entropy heuristic.** A candidate token must contain both a digit and a letter, in addition to
  the length and entropy thresholds. This avoids false positives on header values such as
  `application/x-www-form-urlencoded`.
- **Subprocesses.** Argv only (`shell=False`). Before spawning, the policy engine denies
  shell-interpreter forms (`sh -c`, `cmd /c`, `powershell -Command`, unless
  `commands.allow_shell`), and `proc/argv.py` denies argv that references the live root or
  escapes the workspace with `..`. The child env is built
  from scratch:
  - only `commands.env.passthrough` variables, with secrets replaced by canaries;
  - secret-looking values with no known canary are dropped;
  - proxy and base-URL variables are added.

  On Windows, the passthrough list must include `SYSTEMROOT` for Python and most tools to start.
  stdout/stderr are capped at 1 MiB each (stored as CAS blobs, `truncated` flag). On timeout the
  result is a `tool_error` checkpoint; since Phase 3 the whole process tree is killed (§20). The FS changes a child makes are picked up by the normal workspace scan.
  `db/surface.py` detects external writers (file size/mtime/change counter/WAL signature taken at
  step start) and then takes a full digest. It applies table policy after the fact
  (`readonly_tables`/`deny_tables` ⇒ step aborted, branch DB rebuilt).
- **Approvals.** `require_approval` verdicts (commands, HTTP methods/hosts, commit) go to the
  `ApprovalBroker`. The broker is chosen from `approvals.mode`:
  - `interactive` (TTY prompt; with no TTY it denies with `by: non_interactive`);
  - `auto_deny`;
  - `auto_approve` (refused unless `FORKVAULT_TEST=1`);
  - an injected `CallbackBroker`.

  Every broker runs under `approvals.timeout_seconds`. A timeout or a broker exception denies
  (`FV-APR-002`). Approval ids are deterministic. Rules with `surface: db` deny writes and DDL
  inside a step, because in-step SQL cannot pause for a human (fail closed).
- **Budget.** `policy/ledger.py` (`RunLedger`, persisted to `runs/<id>/run.json`) replaces the
  planned `shield/budget.py`. Steps and wall time are checked at START (a halted branch creates no
  Node). Staged intents are checked at the gate. LLM calls are pre-checked at worst case and
  reconciled at CHECKPOINT using the model the response reports. An unknown model is denied
  (`FV-BUD-002`).
- **Cassettes** (`.forkvault/cassettes/`) are self-contained JSON with the response body inline
  as base64, so they can be shared across vaults and are not tied to the vault's CAS.
- **Events added.** `proc.started`, `proc.exited`, `secret.detected`, `http.read`,
  `http.intent.staged`, `approval.requested`, `approval.resolved`, `budget.updated`,
  `commit.intent_flushed`, `commit.partial` (§12.2). `EventBus.emit` is thread-safe: the proxy
  thread and the step thread share one gap-free `seq`.

---

## 20. Phase 3 implementation notes (normative where they refine earlier sections)

- **Scope.** By request, Phase 3 delivered parallel time travel, the derived DAG index,
  cross-branch compare, process-tree containment, the Python SDK and optional MCP adapter, and
  (pulled forward from Phase 4) the FastAPI + WebSocket server and its OpenAPI contract. §19 lists
  the items of the original Phase 3 gate that Phase 2 already covered. HTTPS interception stays
  deferred (§17.5).
- **Derived DAG index (`core/index.py`, I-11).** `.forkvault/index.sqlite` caches one
  `NodeSummary` per node: state digests, action, outcome, delta counts, the step's `Usage` (its
  budget delta), the lineage `cumulative_usd`, and `NodeMeta` creation data. It also caches alert
  counts per node and per branch: `warn`/`critical` events and `secret.detected`, read from
  `runs/*/events.jsonl`. The sources of truth stay the CAS, `refs/`, `meta/`, and the telemetry
  JSONL.
  - `sync()` is incremental. It indexes nodes reachable from the baseline and the branch heads,
    plus every node with a `meta/` sidecar (so nodes orphaned by a rollback are kept). It tails
    event files from a stored byte offset; a half-written last line waits for the next sync.
  - `rebuild()` deletes the file. It then scans every CAS object whose canonical JSON starts with
    `{"kind":` and re-hashes it under `fv.node.v1`. The canonical `dump()` of a rebuilt index
    equals that of the incrementally synced one.
  - A node known only to the CAS (no sidecar, no ref) is found by a rebuild on lookup.
  - A corrupt sidecar or telemetry line raises `IntegrityError`; it is never skipped.
  - Branch records are always read from `refs/`, never cached.
- **Parallel branches (`core/parallel.py`).**
  - `fork_many(source, names)` validates every name first. It resolves the source to one node and
    one baseline once, then forks each name at that node (`branch_ops.fork_at`). A source branch
    that moves in the meantime therefore cannot split the set.
  - `run_parallel({branch: job})` runs one thread per branch and waits for all of them. ForkVault
    errors become one `ParallelBranchError` (`FV-BR-007`) that keeps the successful results.
    Other exceptions are bugs and are re-raised unchanged.
  - Isolation is structural: each branch has its own workspace, DB copy, intent log, ref, lock,
    and stat cache. The shared services are thread-safe: event bus, ledger, intent status
    sidecar, and CAS writes that race on the same id.
  - Node ids are content hashes, so the heads a branch reaches do not depend on how branches
    interleave. This is tested against serial runs in both orders.
- **Compare (`core/compare.py`).** `compare(a, b)` returns a `Comparison`. `files` and `db` are the
  surface diffs `a → b`. Intent logs are compared as sets of ids: intents staged before the
  branches diverged have the same id on both sides and count as `http_shared`; the rest are
  reported as `http_only_in_from` / `http_only_in_to`. `merge_base` is the nearest common
  first-parent ancestor. CLI: `forkvault compare A B [--patch]`.
- **Process trees (`proc/tree.py`).** No process outlives its step.
  - POSIX: the child starts a new session; the tree is killed with `killpg(SIGKILL)`.
  - Windows: the child starts `CREATE_SUSPENDED`, is assigned to a new Job Object, and only then
    is resumed (`NtResumeProcess`), so even its first grandchild is inside the job.
    `TerminateJobObject` kills the tree.
  - Fallback: if the job cannot be assigned (for example under a restricted token), the runner
    uses `taskkill /T /F` and then a direct kill. If the suspended child cannot even be opened, it
    is killed and the step sees exit code 127.
  - The tree is killed after a timeout **and** after a normal exit. A background grandchild can
    therefore neither write to the workspace after the checkpoint nor hold the capture pipes open.
- **INTERCEPT scan of byte arguments.** Byte values in tool arguments (such as an HTTP body) are
  scanned as decoded text, not as their base64 canonical form. The base64 form tripped the
  entropy heuristic for any body longer than about 18 bytes, a Phase 2 false positive. Hashing
  still uses the canonical bytes.
- **Approval queue (`core/approval_queue.py`).** `RuntimeOptions(approval_queue=True)` installs
  `QueueBroker`; `forkvault serve` and `ForkVaultSession.open(..., approval_queue=True)` use it.
  - A waiting step writes `approvals/<id>.json`, and a resolver writes `<id>.resolution.json`.
  - In-process, a condition variable wakes the waiter; otherwise it polls the file every 50 ms.
    The server and the agent can therefore be different processes.
  - Both files are removed when the broker returns. A stale answer is deleted before a new
    request with the same id is published.
  - The policy `approvals.timeout_seconds` still bounds every wait (timeout ⇒ rejected, fail
    closed).
- **Telemetry hub (`server/hub.py`).** The hub is a sink of the server's own bus, so those events
  arrive with no delay. It also tails other runs' `events.jsonl` (`poll()`, every 0.5 s under
  `serve`) and keeps a bounded history of 1000 events. `subscribe()` snapshots the history and
  registers the live queue under one lock, so a WebSocket client sees no gap and no duplicate
  between backfill and stream.
- **Python SDK (`adapters/session.py`).**
  - `ForkVaultSession.open(project)` opens the vault, or initializes it on first use. A missing
    project directory is a `ConfigError`.
  - `@vault_tool` functions take `ctx: ToolContext` first. Each call runs as one step on the
    *active* session, held in a `ContextVar` so each thread or asyncio task has its own. `with
    session:` or `session.activate()` sets it.
  - `fork`, `fork_many`, `checkout`, and `parallel` return or use branch sessions on the same
    vault.
  - `agent_result(step)` is the JSON an agent should see: status, node id, and either a
    plain-JSON value or the structured error.
- **MCP adapter (`adapters/mcp.py`).**
  - `McpToolBridge.call_tool` runs the step on a worker thread (`asyncio.to_thread`), while the
    MCP client keeps running on the caller's event loop (`run_coroutine_threadsafe`).
  - INTERCEPT runs before the remote call, so a denied call (for example, a secret in the
    arguments) never reaches the MCP server. `isError` results and timeouts checkpoint as
    `tool_error`.
  - `serve_tools` builds a `FastMCP` server whose handlers have the tool's signature without
    `ctx`.
  - An import-graph test asserts that importing `forkvault`, `core`, `adapters`, `adapters.mcp`,
    and `server.app` loads no `mcp` module, and that `core` imports no surface, adapter, or server
    package.
- **Server and OpenAPI.** See §16. `docs/openapi.json` is `create_app(None).openapi()` serialized
  with sorted keys. `forkvault openapi` and `python -m forkvault.server.openapi` regenerate it, and
  a contract test fails on drift. If `cockpit/dist/` exists (or `serve --static-dir` is given), it
  is mounted at `/` after the API routes. The test client needs `httpx2`, a dev dependency,
  because Starlette deprecated `httpx` for its `TestClient`.

---

## 21. Phase 4 implementation notes (normative where they refine earlier sections)

- **Scope.** The Cockpit web app (`cockpit/`, React 19 + TypeScript + Vite) on top of the Phase 3
  server. `cockpit/DESIGN.md` is its UI specification. The server, REST routes, and WebSocket
  contract are unchanged except as listed here.
- **Event JSON Schema (`telemetry/jsonschema.py`).** `event_catalog_schema()` is one JSON Schema
  document, `ForkVaultEventCatalog`, with `envelope` (`EventEnvelope`) and `data` (one property
  per event `type`, from `DATA_MODELS`), built with pydantic's `models_json_schema` in
  serialization mode. `forkvault event-schema` writes `docs/events.schema.json`. A contract test
  fails if the committed file differs from the models or misses a type.
- **TypeScript codegen.** `cockpit/scripts/codegen.mjs` generates `src/api/generated/openapi.ts`
  (from `docs/openapi.json`) and `src/api/generated/events.ts` (from `docs/events.schema.json`).
  `--check` regenerates in memory and exits 1 on any difference. `npm test` runs it, so a backend
  contract change without regenerated types fails the frontend gate. Generated files are never
  hand-edited.
- **Launch URL and token handling.** `server/launch.cockpit_url` puts the token in the URL
  fragment, which browsers never send, so it stays out of server and proxy logs. The app reads it
  once, removes it from the address bar (`history.replaceState`), and keeps it in
  `sessionStorage`, which is scoped to the tab. A 401 or WS close `4401` clears it and returns to
  the token gate; `4403` shows the origin error. The app never sends cookies
  (`credentials: "omit"`).
- **Client security posture.** The production build has a Content-Security-Policy meta tag:
  `default-src 'none'`, `script-src 'self'`, and `connect-src 'self'` plus loopback `ws:`. There
  are no third-party origins, fonts are bundled, and the referrer policy is `no-referrer`.
  Telemetry and API payloads carry fingerprints only (I-10). A frontend test asserts that the
  captured demo telemetry contains no demo secret value.
- **WebSocket runtime.** uvicorn needs a WebSocket library for `/ws/telemetry`. Without one it
  answers every upgrade with 404, and `TestClient` (which bypasses uvicorn) cannot notice.
  `websockets` is therefore a runtime dependency. `tests/integration/test_serve_real.py` serves
  over a real socket, then checks the static UI, the bearer check, the backlog stream, and the
  refused foreign `Origin` (HTTP 403 on upgrade).
- **Live stream semantics in the client.** `TelemetryLink` dedupes frames by `event_id`, delivers
  them in 60 ms batches, and reconnects with backoff (0.5, 1, 2, 4, then 8 s). After a reconnect,
  the server's replayed history is deduplicated, and the REST state is re-read once to cover the
  gap. Close codes `4401` and `4403` are final. The client ignores unknown frames and payloads it
  cannot summarize (§12 additive versioning).
- **Derived views (no new server state).**
  - *Attempts.* A denied or aborted step has no node (§7). The UI groups events by
    `(run_id, branch, step_seq, ordinal)` and draws a blocked dead-end stub from the checkpoint at
    `step_seq - 1` on that branch. The stub is never presented as a checkpoint.
  - *Committed.* The baseline and its ancestors.
  - *Partial commit.* The newest `commit.*` event of a branch is `commit.partial`. This shows a
    Recover action in the top bar and a warning in the commit flight check.
- **Layouts.** One Dagre layout model serves both stage engines. The 2D graph is top-to-bottom,
  with branches as columns. The 3D vault is left-to-right, with forks lifted one level per lane.
  The 3D vault is lazy-loaded, falls back to a notice when WebGL is unavailable, and disposes
  every geometry, material, and texture it allocates (asserted in tests).
- **Offline demo.** `examples/cockpit_demo.py` builds a three-branch billing incident: a careful
  fork with staged POSTs, and an aggressive fork whose cleanup script the canary blocks. It then
  serves the Cockpit while a scripted agent keeps working and waits on a `require_approval`
  deploy. `python examples/cockpit_demo.py` (after `cd cockpit && npm ci && npm run build`).


---

## 22. Phase 5 implementation notes (normative where they refine earlier sections)

- **Scope.** Release polish: a fix to the Secret Shield's entropy heuristic, the live Claude agent
  (§13), opt-in live tests, an offline benchmark suite (`bench/`), cross-platform CI, and a
  portability audit of `proc/tree.py` and `fs/`. The optional Postgres adapter (§6.2) is still
  not built.
- **Entropy heuristic in URLs (`shield/patterns.entropy_candidates`).** The candidate regex treated
  the `:` of `scheme://` and of `host:port` as an assignment separator. So
  `http://127.0.0.1:8080/api/v1/incidents/billing-reconcile` was scored as the single token
  `8080/api/v1/…`, and the verdict depended on the port digits and the host spelling. With
  ephemeral loopback ports this made benign requests fail intermittently.
  - URL context is recognized only when the `:` is a scheme separator (a scheme before it, `//`
    after it) or a port separator (`//[userinfo@]host` before it, digits followed by `/` or the
    end after it).
  - In URL context each host label (split on `.`) and each path segment (split on `/`) is its own
    candidate. It must meet the same length, digit+letter, entropy, and allowlist rules.
  - Assignment contexts (`k=v`, `Header: v`, query values, JSON values) still score the whole
    value. An AWS-style secret with internal `/` is still caught in those contexts.
  - Unchanged: known secrets in every encoding, canaries, placeholders, and the built-in
    patterns. A random path segment, subdomain, userinfo password, or query value still trips.
  - Residual: a high-entropy secret split by `/` into segments shorter than `min_length`, placed
    in a URL *path*, is not flagged by entropy. The known-secret matcher still blocks it when the
    value is known.
- **Live agent (`agents/anthropic_agent.py`, `claude_wire.py`, `claude_tools.py`).**
  - *Loop.* A manual loop, not the SDK tool runner: ForkVault must gate every call before it runs
    and must stop the moment the budget halts the branch. One model call is one `llm.call` step.
    Each `tool_use` block becomes one step (`tool.call`, `fs.write`, `db.execute`,
    `http.request`, or `proc.exec`), so it passes INTERCEPT. All `tool_result`s of a turn go back
    in one user message, with `is_error` set when the step was not `ok`.
  - *Request shape.* `build_request` sets `thinking: {type: adaptive}`, `tool_choice: auto`,
    `output_config.effort`, and strict tool schemas without length/count constraints.
    `check_request_shape` raises `ConfigError FV-CFG-002` for `temperature`/`top_p`/`top_k`,
    `budget_tokens`, non-adaptive thinking, forced `tool_choice`, a missing effort, or a trailing
    assistant message. The one exception: after `pause_turn`, the paused response is re-sent as
    the last message (`resume=True`). Opus 5.5 and Sonnet 5.5 send
    `fallbacks: "default"` with beta `server-side-fallback-2026-07-01`. Haiku 5.5 has no
    server-side fallback, so it sends neither.
  - *Responses.* Responses are read by `block.type`, from SDK objects or plain dicts. Unknown
    block types are ignored. The raw `content` is appended to the history unchanged (thinking
    blocks and signatures included). `stop_reason` handling: `tool_use` runs the tools; `pause_turn`
    re-sends, capped by `max_pause_resumes`; `refusal` stops, and its content is never appended or
    acted on; `max_tokens` stops; `end_turn`, `stop_sequence`, and unknown reasons complete.
  - *Budget.* The pre-check estimates input as serialized request bytes / 2 + 512, which
    over-estimates and so fails closed. Reconcile charges `usage.iterations` per attempt at the
    price of the model that ran it. Attempts without a `model` (compaction) are priced as the
    serving model, and with no `iterations` the top-level usage is charged to `response.model`.
    Cache writes are folded into input tokens at 2× (the 1-hour TTL rate), so spend is never
    under-counted. The hashed `Usage` model is unchanged (I-03). After every call the agent
    re-reads the branch status: a reconcile above a cap checkpoints the call and then halts the
    branch (§11), and the loop stops before any tool runs.
  - *Inputs and errors.* Tool inputs are parsed into `extra="forbid"`, `strict` pydantic models.
    An unknown tool or invalid input still runs as a `tool.call` step that ends in `tool_error`, so
    it is scanned and recorded. An SDK/API exception is captured as a `tool_error` on the
    `llm.call` step (nothing is charged) and ends the run with status `api_error`.
  - *Secrets.* The task text and every tool result pass `Shield.redact` before entering the
    conversation (I-10 on the model channel). Real child processes never see the API key: it is
    not in `commands.env.passthrough`. The live demo also adds it to the vault's environ, so the
    shield knows it as a secret and blocks it on every egress path.
  - *SDK.* The `anthropic` SDK is optional (`[anthropic]`). It is imported lazily with
    `importlib`, so `mypy --strict` and the offline tests need neither the SDK nor the network.
    `AnthropicMessages` uses `client.beta.messages` and streams when `max_tokens` exceeds 16000.
- **Live tests (`tests/live/`).** Collected only with `-m live` and `FORKVAULT_LIVE=1`, and
  skipped without `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN`. Their `conftest.py` lifts the
  loopback guard for that directory only. Each test runs under the demo policy's
  `max_usd: "0.50"`. It re-checks every request actually sent against `check_request_shape`,
  asserts that the ledger equals the priced `usage` of the responses received, and asserts zero
  live mutation (no commit). The model defaults to `claude-haiku-5-5` (`FORKVAULT_LIVE_MODEL`
  overrides it). The library default stays `claude-opus-5-5`.
- **Benchmarks (`bench/`).** `python -m bench.run [--iterations N | --quick] [--out-dir DIR]`.
  - Offline and deterministic in identity: seeded ids, a stepping clock, an explicit child env,
    and a stdlib loopback server. Only the timings vary.
  - An attack counts as *caught* only if every check holds: it was blocked with a ForkVault code,
    no new upstream request arrived, and the sandbox is in the expected state. Live mutation is
    measured separately by hashing every live file (the live DB included) around each attempt.
    Intentional commits are counted apart.
  - Attack payloads target decoys inside the temp project. A defense regression therefore shows
    up as a measured mutation, never as real damage.
  - `RESULTS.md` is rendered only from `results.json`, and a test asserts
    `render(results.json) == RESULTS.md`. Overhead is ForkVault p50 − raw p50, using
    nearest-rank percentiles after 2 warm-up runs. Numbers depend on the platform, mostly on
    fsync cost.
- **CI (`.github/workflows/ci.yml`).**
  - Python job: `ruff format --check`, `ruff check`, `mypy`, then
    `pytest -m "not live"` with the 90% branch-coverage gate, on Ubuntu, macOS, and Windows ×
    3.12/3.13. Install: `.[dev,anthropic,mcp]`.
  - Cockpit job: `npm ci`, `codegen:check`, `typecheck`, `lint`, `test`, `build`.
  - A `live` job runs only on a manual `workflow_dispatch` with `live: true` and the
    `ANTHROPIC_API_KEY` secret.
- **Portability audit.**
  - *macOS `clonefile`.* It copies the read-only bits of the CAS object; `_reflink` already resets
    the clone to 0644 before applying the tracked mode.
  - *Linux `FICLONE`.* It clones into a fresh 0644 fd and unlinks the target on failure.
  - *Group kill.* `ProcessTree._kill_group` used to switch to the Windows-only fallback after an
    `EPERM` from `killpg`, which made every later kill a no-op on POSIX. macOS returns `EPERM` for
    a group that holds only zombies. It now ignores `ESRCH`/`EPERM` and stays in `group` mode;
    a cross-platform test patches `killpg`.
  - *Known residual.* After a normal exit the runner reaps the session leader before it calls
    `killpg`. If the group is empty by then, its id could in principle be reused by an unrelated
    new session in that window. That requires the PID space to wrap within microseconds. The fix
    is to wait with `waitid(..., WNOWAIT)`, `killpg`, and then reap. It is deferred because
    `os.waitid` exists on macOS only from Python 3.13.

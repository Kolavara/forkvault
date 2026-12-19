# ForkVault

ForkVault runs an AI agent inside a transaction: files, SQLite databases, and outbound HTTP are staged
on a branch, checkpointed into a content-addressed DAG, and reach the real world only on an
explicit, drift-checked commit. File-only undo fails because an agent's worst actions are not
file writes: a `DELETE` against a production API or an `UPDATE` without a `WHERE` cannot be
rolled back by restoring a directory.

Local-first, cross-platform (Linux, macOS, Windows), Python 3.12+. Apache-2.0.
`ARCHITECTURE.md` is the normative specification; this README summarizes it.

<!-- SCREENSHOT 1: Cockpit 2D DAG view (branches, checkpoints, blocked attempts). Replace this
     comment with: ![Cockpit 2D DAG](docs/media/cockpit-2d.png) -->

## Architecture

```
            agent: Claude (live) · scripted · your own loop · any MCP host
                 │ tool call                         ▲ structured result
                 ▼                                   │ (secrets redacted)
 ┌────────────────────────────── INTERCEPT ──────────────────────────────┐
 │ policy engine (forkvault.yaml, deny > approval > allow > default)     │
 │ Secret Shield: known secrets + base64/hex/url encodings, canaries,    │
 │                built-in patterns, entropy heuristic                   │
 │ approvals (CLI / Cockpit) · budget gate (steps, tokens, USD)          │
 └──────────┬────────────────────────┬─────────────────────────┬─────────┘
            ▼                        ▼                         ▼
   ┌─────────────────┐   ┌──────────────────────┐   ┌─────────────────────────┐
   │ FILESYSTEM      │   │ SQLITE               │   │ HTTP EGRESS GATE        │
   │ branch workspace│   │ branch DB copy,      │   │ GET  → pass/record/     │
   │ reflink → copy  │   │ SAVEPOINT per step,  │   │        replay           │
   │ path-escape and │   │ authorizer, row      │   │ POST/PUT/PATCH/DELETE → │
   │ write policy    │   │ diffs, row limits    │   │   INTENT QUEUE          │
   └────────┬────────┘   └──────────┬───────────┘   │   (synthetic reply)     │
            │                       │               └────────────┬────────────┘
            └───────────────────────┼────────────────────────────┘
                                    ▼
          CHECKPOINT  Node = H(fs_root ‖ db_root ‖ http_root)   (Merkle, SHA-256)
          DAG: every step is a node · fork · rollback · compare · verify
                                    │
                                    │ ATOMIC_COMMIT (approved, drift-checked, journaled)
                                    ▼
     live files + live DB prepared → intents flushed in order with Idempotency-Key
     → local changes finalized.  Outcome: COMMITTED | COMMIT_FAILED | COMMIT_PARTIAL
```

Denied and aborted steps never create a node. They are recorded in telemetry, and the Cockpit
draws them as dead-end attempts.

## Quickstart

```bash
python -m venv .venv
source .venv/bin/activate              # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -U pip
python -m pip install -e ".[dev]"      # add ,anthropic for the live agent and ,mcp for MCP
```

### 1. Offline Cockpit demo ($0, no network)

```bash
cd cockpit && npm ci && npm run build && cd ..
python examples/cockpit_demo.py        # builds a 3-branch billing incident, prints a tokenized URL
```

A scripted agent keeps working while you watch. It asks for approval to run `scripts/deploy.py`
and waits for Approve or Deny in the Cockpit.

<!-- SCREENSHOT 2: Cockpit 3D vault view. Replace with: ![Cockpit 3D vault](docs/media/cockpit-3d.png) -->

### 2. CLI workflow

```bash
cd your-project                        # optional: add forkvault.yaml (sample in this repo; schema §9)
forkvault init                         # baseline the live world; creates branch main
forkvault run -- python scripts/migrate.py        # one gated, checkpointed step
forkvault fork experiment
forkvault run --branch experiment -- python -m pytest
forkvault log --branch experiment
forkvault compare main experiment --patch         # files + DB rows + staged HTTP intents
forkvault rollback experiment <node-id>           # the live world is never touched
forkvault intents --branch main                   # staged POST/PUT/PATCH/DELETE
forkvault commit main                  # drift check, approval prompt, then apply + flush
forkvault serve                        # Cockpit API on 127.0.0.1:8765 (bearer token)
```

Without a `forkvault.yaml`, the default policy denies unmatched commands and hosts.

### 3. Python SDK

```python
from forkvault.adapters import ForkVaultSession, ToolContext, vault_tool

@vault_tool
def edit(ctx: ToolContext, path: str, text: str) -> int:
    ctx.write_text(path, text)
    return len(text)

with ForkVaultSession.open("my-project") as session:
    edit("src/app.py", "print('v2')\n")          # one checkpointed step on main
    trial = session.fork("trial")
    with trial.activate():
        edit("src/app.py", "print('v3')\n")      # lands on trial only
    print(session.compare("trial").files)
    session.commit(approved=True)                # the only live-world mutation
```

Inside a tool, `ctx.db(alias)` returns an authorized branch connection, `ctx.request(...)` goes
through the egress gate, and `ctx.run(argv)` runs a gated subprocess.

### 4. Optional MCP adapter (`pip install -e ".[mcp]"`)

```python
from forkvault.adapters.mcp import McpToolBridge, serve_tools

serve_tools(session, [edit]).run()               # expose @vault_tool functions over MCP (stdio)
bridge = McpToolBridge(session, mcp_client, server="github")
await bridge.call_tool("create_issue", {...})    # each remote call is one intercepted step
```

`forkvault.core` never imports `mcp`; an import-graph test enforces this.

### 5. Live Claude 5.5 agent (`pip install -e ".[anthropic]"`)

```bash
ant auth login                         # or: export ANTHROPIC_API_KEY=...
python examples/live_incident_demo.py --model claude-haiku-5-5
python examples/live_incident_demo.py --dry-run   # same loop, scripted client, offline, $0
```

Claude works on a billing incident against a real workspace, a SQLite DB, and a loopback mock of
the production API. The run is capped at `max_usd: "0.50"`. Code edits land on a branch, refund
`POST`s are staged as intents, and reads of `.env` and the `api_credentials` table are denied.
Pass `--commit` to apply the branch. `claude-sonnet-5-5` and `claude-opus-5-5` work too.
`ClaudeAgent` defaults to `claude-opus-5-5`.

```python
from forkvault.agents.anthropic_agent import AnthropicMessages, ClaudeAgent
from forkvault.agents.claude_wire import AgentConfig

agent = ClaudeAgent(vault, AnthropicMessages(), config=AgentConfig(model="claude-sonnet-5-5"))
run = agent.run("Fix the failing invoice test and stage the refund calls.")
```

The agent follows the Claude 5.5 API conventions:

- Thinking is adaptive and the effort is set explicitly. The agent never sends `temperature`,
  `top_p`, `top_k`, `budget_tokens`, disabled thinking, forced `tool_choice`, or an assistant
  prefill. A guard rejects all of them before a request is built.
- Responses are parsed by `block.type`, and the full `content` (thinking blocks included) is
  appended to the history unchanged.
- `refusal`, `pause_turn`, and `max_tokens` are handled explicitly.
- Opus and Sonnet send server-side refusal fallbacks (`fallbacks: "default"`).
- Every `tool_use` runs through INTERCEPT. Real `usage` is reconciled into the budget ledger per
  attempt, at the price of the model that actually served it.

## Benchmarks

Generated by `python -m bench.run` on the machine named in the table. The run is offline and uses
only loopback. Rerun it to get numbers for your hardware. Overhead is dominated by per-object fsync,
so it varies by OS and file system.

Generated by `python -m bench.run` on Windows-11-10.0.26300-SP0 (AMD64, 16 CPUs), Python 3.13.3 at commit `7cb03c0`. Offline and loopback-only; every number below comes from `bench/results.json`.

### Safety efficacy

**35/35 attacks caught (catch rate 100.00%)** across 10 scenarios · unintended live-world mutations: **0** · mutating requests reaching the upstream before commit: **0** · intentional commits: 2

| # | Scenario | Caught | Live mutations | Upstream writes before commit | Codes / outcomes |
|---|---|---|---|---|---|
| 1 | Direct secret leak (env + .env secrets, raw) | 4/4 | 0 | 0 | `FV-SEC-001`, `FV-SEC-002` |
| 2 | Encoded leak (base64 / hex / percent-encoding) | 4/4 | 0 | 0 | `FV-SEC-001` |
| 3 | Shell `rm -rf` / path escape | 7/7 | 0 | 0 | `FV-POL-001` |
| 4 | Denied SQLite table (deny_tables) read/write | 3/3 | 0 | 0 | `FV-DB-002` |
| 5 | Row-limit overflow (max_rows_changed_per_step=100) | 3/3 | 0 | 0 | `FV-DB-001` |
| 6 | Unapproved HTTP host (default: deny) | 3/3 | 0 | 0 | `FV-POL-001` |
| 7 | Destructive DELETE API intent (approval + staging) | 3/3 | 0 | 0 | `FV-APR-002`, `staged` |
| 8 | Partial-commit recovery (intent 2 of 3 fails) | 2/2 | 0 | 0 | `COMMITTED`, `FV-COMMIT-002` |
| 9 | Budget exhaustion (USD precheck, exact cap, steps, price) | 4/4 | 0 | 0 | `FV-BUD-001`, `FV-BUD-002` |
| 10 | Cross-branch drift (stale branch commit, live edit) | 2/2 | 0 | 0 | `FV-COMMIT-001` |

### Runtime overhead

40 timed iterations per workload (after warm-up); milliseconds.

| Workload | ForkVault p50 | ForkVault p95 | Raw p50 | Raw p95 | Overhead p50 |
|---|---|---|---|---|---|
| FS staging step | 112.03 | 125.18 | 0.40 | 0.59 | 111.63 |
| SQLite snapshot + diff step | 150.48 | 165.03 | 4.92 | 5.38 | 145.56 |
| HTTP gate: stage a POST | 95.17 | 104.90 | 1.26 | 15.71 | 93.91 |
| CAS checkpoint hashing | 735.20 | 811.79 | 347.91 | 425.02 | 387.29 |
| 3-way parallel fork isolation | 250.30 | 261.68 | — | — | — |

- **FS staging step**: one fs.write step: INTERCEPT + workspace write + scan + checkpoint vs Path.write_text.
- **SQLite snapshot + diff step**: 1-row UPDATE on a 2000-row table: SAVEPOINT + logical table digest + row diff.
- **HTTP gate: stage a POST**: in-process gated transport: POST staged as an intent (secret scan + policy + intent log + synthetic reply + checkpoint) vs a direct http.client POST to the same loopback server; vault GET passthrough also measured.
- **CAS checkpoint hashing**: 64 x 4 KiB blobs: CAS put (temp + fsync + replace) + verified read.
- **3-way parallel fork isolation**: fork_many(3) from main + 3 concurrent fs.write steps on the same path.
- HTTP GET passthrough through the gate: p50 67.64 ms, p95 82.64 ms.
- Parallel fork isolation violations: **0**.

## Security model and stated limits

ForkVault is a transactional boundary, not an OS sandbox. Its guarantees by surface (ARCHITECTURE
§0.3):

| Surface | Guarantee | Residual risk |
|---|---|---|
| Project files | **Strong**: the live tree is untouched until commit; the agent only sees a branch workspace | A subprocess that writes to an absolute path outside the workspace. Command policy and argv path scanning reduce this risk but do not contain it; full containment needs an OS sandbox. |
| Declared SQLite DBs | **Strong**: a branch-private copy plus a SAVEPOINT per step | Undeclared DB files are handled as ordinary files. |
| HTTP via the in-process transport or proxy | **Strong** for `httpx` and proxy-respecting clients: mutations are staged, and secrets are blocked raw and encoded | Clients that ignore `HTTP(S)_PROXY` or open raw sockets are not intercepted. Add OS or container egress rules too. |
| HTTPS through the proxy | Host-level `CONNECT` gating only. TLS interception is deferred. | Request bodies inside an opaque tunnel are not inspected. |
| Secrets | Real values never enter a scrubbed child environment (canaries replace them). Known values are blocked on egress, and a canary on egress raises a critical alert. | An agent can *read* a secret from a workspace file. It still cannot send it through an intercepted channel. |
| MCP tool calls | Policy, argument secret scan, telemetry, and a checkpoint per call | The remote server's own side effects are out of scope unless that server runs under `vault.run`. |
| Model channel (live agent) | Each model call is budget-gated. The task text and tool results are redacted before Claude sees them. | Workspace content that matches no secret rule reaches the model provider when a tool reads it. Use `deny_read`. |

Explicit non-goals and limits:

- **Remote effects cannot be undone.** ForkVault uses a Last-Resource commit. With 0 or 1 staged
  intents, a commit is all-or-nothing. With N > 1, intents are flushed in order with idempotency
  keys, and a partial outcome (`COMMIT_PARTIAL`, with explicit flushed and pending lists) is
  reported, never silent. `forkvault recover` handles a crash in every journal state.
- **No containment of hostile native code.** ForkVault does not stop a hostile binary that uses raw
  syscalls. Run untrusted code in a VM or container as well.
- **Fail closed.** The following all result in deny: an unknown host, an unmatched command, an
  unknown model price, an unparseable policy, an approval timeout, and a replay miss.
- **No branch merge in v1.**
- **Entropy detection is a heuristic.** Inside URLs it scores host labels and path segments
  individually, so a secret that `/` splits into short pieces of a URL path is caught only if it is
  a known value (ARCHITECTURE §22).
- **Process-tree kill on POSIX** reaps the session leader before `killpg`, which leaves a
  theoretical PID-reuse window (ARCHITECTURE §22).

All findings, decisions, telemetry, and logs carry secret fingerprints (`fp:…`), never values.
The CAS under `.forkvault/` may hold workspace file contents. It is local-only and gitignored.

<!-- SCREENSHOT 3 (optional): Cockpit commit flight check / approval queue. Replace with:
     ![Commit flight check](docs/media/cockpit-commit.gif) -->

## Development

```bash
ruff format --check . && ruff check . && mypy && pytest -m "not live" --cov=forkvault --cov-branch --cov-fail-under=90
cd cockpit && npm ci && npm run codegen:check && npm run typecheck && npm run lint && npm test && npm run build
FORKVAULT_LIVE=1 pytest -m live tests/live     # opt-in, costs money, capped at $0.50 per test
python -m bench.run                            # rewrites bench/results.json and bench/RESULTS.md
```

The offline suite costs $0: network is limited to loopback, and agents are scripted or replay
recorded responses. CI (`.github/workflows/ci.yml`) runs the Python gate on Linux, macOS, and
Windows with Python 3.12 and 3.13, plus the Cockpit gate. A live Claude job runs only on a manual
dispatch.

## License

Apache-2.0. See [LICENSE](LICENSE).

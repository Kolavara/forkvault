# Cockpit design spec

The Cockpit is a local instrument for one job: watch an agent work inside the vault, inspect what
each checkpoint did to files, rows, and the outside world, and decide what reaches the live
project. It is not a dashboard and not a marketing surface. Every pixel either shows state from
the backend or is an affordance for changing it.

Normative backend contract: `ARCHITECTURE.md` §12 (events), §16 (API), §20–21. Types are generated
from `docs/openapi.json` and `docs/events.schema.json` (`npm run codegen`; `npm test` fails on
drift).

## 1. Principles

1. **Only real data.** No placeholder numbers, no demo stats, no invented fields. If the API does
   not carry a value, the UI does not show one (see §6 for what we derive, and how).
2. **Color is a signal, never decoration.** Neutral greys carry structure. Four semantic hues
   carry meaning and nothing else (§3). If everything is fine, the screen is mostly grey.
3. **Show the safety story.** The single most important fact on screen is "nothing has touched
   the live world yet". Staged intents say what the agent *was told* (synthetic status) next to
   what will *actually* be sent at commit.
4. **Machined, quiet, dense.** 1px borders, 2–4px corners, no shadows except one for floating
   layers, tabular figures everywhere numbers change, monospace only for machine strings.
5. **Keyboard first.** Every action is reachable from `Ctrl/Cmd+K`; the common ones have keys.

## 2. Layout (100vh workbench, min 1280×720)

```
┌ TopBar 48px ─────────────────────────────────────────────────────────────────────┐
│ mark  project  [branch ▾]   │   budget meters (spend · steps · tokens · intents)  │  ● live  ⌘K  ⚑2  Fork Rollback Commit │
├──────────────────────────────────────────────┬─┬─────────────────────────────────┤
│ Stage (default 58%)                          │┃│ Inspector (42%, 380–760px)       │
│  [2D graph | 3D vault]  [Compare]  [Fit]     │┃│  node header (digest, parent…)   │
│  approval bar (opens in flow when pending)   │┃│  Files · Database · HTTP · Shield│
│  React Flow DAG  /  Three.js vault (lazy)    │┃│  tab body (scrolls)              │
├──────────────────────────────────────────────┴─┴─────────────────────────────────┤
│ Telemetry console (` to toggle; 28px status strip when closed, 240px open)        │
└───────────────────────────────────────────────────────────────────────────────────┘
```

- The view switch, Compare, and Fit sit **on the stage**, not in the top bar: controls live next to
  what they control, and the top bar stays readable at 1280px. The stage toolbar and the approval
  bar are in the layout flow, not floating: the canvas shrinks rather than hiding checkpoints.
- The splitter is a real separator (`role="separator"`, arrow keys move it 24px, double-click
  resets).

## 3. Color

| Token | Value | Meaning (exclusive) |
|---|---|---|
| `--bg-canvas` | `#08090B` | stage background, with a `#151820` dot matrix |
| `--bg-panel` / `--bg-elevated` | `#0E1014` / `#151820` | panels / raised controls, popovers |
| `--border-subtle` / `--border-strong` | `#1F242E` / `#323948` | structure / hover, focus-adjacent |
| `--text-primary` / `--text-secondary` | `#F0F2F5` / `#8A93A5` | content / labels |
| `--text-muted` | `#737C8F` | tertiary text. The brief's `#525B6C` is 2.8:1 on panels (fails WCAG AA); it is kept as `--line-tick` for non-text marks only |
| `--accent-signal` | `#FF4D2E` | danger only: shield blocks, denials, critical alerts, destructive confirms |
| `--semantic-commit` | `#1FBF75` | committed (≤ baseline), diff additions, verified |
| `--semantic-staged` | `#E5A93C` | staged intents, pending approvals, budget > 80% |
| `--semantic-branch` | `#4C9AFF` | fork rails and branch identity |

**Focus and selection are white, not vermilion.** The brief used vermilion for both "danger"
and "active focus", which makes a selected node look like an alert. Selection uses a white
1px ring with corner ticks; vermilion stays unambiguous.

## 4. Type

- **IBM Plex Sans** (UI) and **JetBrains Mono** (hashes, paths, diffs, SQL values, HTTP, argv).
  Both are bundled with `@fontsource` (no network request: a security tool must not call a font
  CDN). The brief's third face (Space Grotesk) was dropped: two families are enough, and the
  wordmark is drawn as SVG.
- Scale: 11 / 12 / 13 / 15px; labels are sentence case (no all-caps eyebrows).
- `font-variant-numeric: tabular-nums` on every number that updates.

## 5. Contract map (where every element gets its data)

| UI element | Source |
|---|---|
| Branch list, heads, status, alert counts | `GET /api/status` → `branches` (and `GET /api/dag`) |
| DAG nodes and edges | `GET /api/dag` (`NodeSummary`, `DagEdge`) |
| Committed state | node is the baseline or one of its ancestors (`DagView.baseline` + edges) |
| Node header, decisions, files, rows, intents | `GET /api/nodes/{id}` (immutable: cached forever by id) |
| Unified file patches | `GET /api/diff?from_id=<parent>&to_id=<node>&patch=true` |
| Compare A → B | `GET /api/diff?from_id=A&to_id=B&patch=true` (`merge_base`, http only-in-from/to/shared) |
| Budget meters | caps from `/api/status.budget.caps`; spend from the latest `budget.updated` event, else `/api/status.budget.spent` |
| Approvals | `GET /api/approvals`, `POST /api/approvals/{id}`; refreshed on `approval.*` events |
| Fork / Rollback / Commit / Recover | `POST /api/branches/fork`, `/{name}/rollback`, `/{name}/commit`, `/{name}/recover` |
| Telemetry console | `WS /ws/telemetry?token=` (history, then live), deduplicated by `event_id` |

## 6. Deviations from the original brief, and why

| Brief asked for | Reality in the contract | What the Cockpit does |
|---|---|---|
| A "SHIELD BLOCKED" **node** | A denied or aborted step creates **no node** (Phase 1 invariant). | Blocked attempts render as dashed vermilion **dead-end stubs** hanging off the checkpoint they were attempted from, derived from `step.denied` / `secret.detected` telemetry. Clicking one opens the incident in the Shield tab. |
| JSON body preview on intents | `HttpIntent.body` is a CAS hash; there is no blob endpoint. | Show the body digest and media type, headers (stored pre-injection, so never a bound secret), idempotency key, and the synthetic status the agent saw. |
| Bound-credential fingerprint badge | Not in `HttpIntent`. | Omitted. |
| STAGED / FLUSHED / FAILED per intent | Not in `HttpIntent`. | Derived from `commit.intent_flushed` events (`ok` → flushed, else failed); otherwise staged. |
| Subprocess stdout / stderr | Only blob hashes in `proc.exited`. | Show argv, cwd, exit code, duration, timeout, truncation, and output digests. |
| Branch dropdown switches the active branch | The server's active branch is fixed at launch. | The dropdown picks the **target branch** for Fork / Rollback / Commit. |
| "Recover when a partial commit exists" | No state flag. | Shown when a branch's last commit event is `commit.partial`; always available in `⌘K`. |
| Token in fragment **or** query | A query token reaches server logs and history. | Fragment only (`#token=`), stripped with `history.replaceState` and held in `sessionStorage`. `forkvault serve` prints this URL. |

## 7. Stage

**2D (default).** `@xyflow/react` with a Dagre `TB` layout: time flows down; branches are
columns, and the first checkpoint of each fork carries a lane tag. A DAG that fits at a readable
zoom is fitted; a larger one opens on the newest checkpoint (where the agents are working) placed
low in the frame, so the forks above it stay visible. `F` fits everything. Node card (192×72): status glyph, short hash, step number; action kind and
target; `FS n / DB n / HTTP n` badges only when non-zero; a lock glyph when committed; alert counts.
Branch heads carry a branch tag. Blocked attempts are dashed stubs. Edges animate only for 4s
after a checkpoint lands (honest motion: something just happened). Minimap and zoom controls
are styled to the instrument. `Shift+Click` picks a compare pair (A then B).

**3D (lazy chunk, `three` only loads when opened).** The same model with a Dagre `LR` layout,
mapped onto an X/Z plane, forks lifted one level per lane. The camera opens on an elevated
off-axis three-quarter view, fitted to the bounding sphere but capped, so a long history trails
off rather than shrinking to specks. Fog follows the orbit distance, so the subject stays crisp at
any zoom. Head tags are screen-sized sprites drawn over geometry. Each mount owns a fresh
`<canvas>` (a context lost on dispose cannot host the next renderer). Rails
are `TubeGeometry` splines, checkpoints are rounded obsidian blocks (`MeshPhysicalMaterial` with
an edge wireframe in their status color), blocked attempts are pulsing vermilion wireframe cages.
Pulses travel along edges created in the last few seconds. Raycast hover tooltip, click selects
(syncs the Inspector), `Shift+Click` compares, `Reset camera` refits. `prefers-reduced-motion`
disables pulses, damping, and auto-motion and renders on demand only. Unmount disposes every
geometry, material, texture, the PMREM environment, controls, observers, and the renderer, then
forces context loss. With no WebGL (headless tests, disabled GPU), a fallback panel offers the
2D graph.

## 8. Inspector

Header: step number and action; full `sha256:` digest (selectable, one-click copy); parent link;
branch, outcome, timestamp, and lineage spend. Tabs (animated underline, counts in tabs):

- **Files**: file list (op glyph, path, +/− counts) above a unified diff with old/new line
  numbers, +/− gutters, and Prism highlighting by extension. Binary files say so.
- **Database**: grouped by `db.table`; `INSERT` / `UPDATE` / `DELETE` rows. Updates show only
  changed columns as `before → after`; `REAL`, `BLOB`, and non-NFC text values are decoded labels
  (`1.5`, `blob sha256:…`). DDL shows its SQL.
- **HTTP**: one card per intent: method, host, path, flush state, what the agent was told
  (synthetic status), idempotency key, headers, body digest. A banner states that nothing was
  sent.
- **Shield & Proc**: policy decisions (effect, surface, rule, reason, findings by fingerprint),
  process runs, secret detections, and denials for this step.

## 9. Commit flight check

Opens on Commit. It loads `diff(baseline → branch head)` and lists exactly what will apply: files,
DB rows by table and op, and the ordered list of HTTP intents that will be sent for real. If more
than one intent is staged, it explains last-resource semantics: intents flush in order, so a
failure after the first yields `COMMIT_PARTIAL`, and Recover resolves the journal. When the
policy requires commit approval, it says that confirming *is* the approval. The default focus is
Cancel. Errors show their `FV-` code.

## 10. Keyboard

| Key | Action |
|---|---|
| `Ctrl/Cmd+K` | command palette (hashes, branches, actions, views) |
| `` ` `` | toggle telemetry console |
| `1` / `2` | 2D graph / 3D vault |
| `J` / `K` | next / previous checkpoint (seq order) |
| `C` | compare mode (next two clicks pick A and B) |
| `F` | fit view / reset camera |
| `Esc` | close overlay, else clear compare, else clear selection |

Single-letter keys are ignored while typing in an input.

## 11. Security posture of the client

- Token: fragment-only, stripped immediately, `sessionStorage` (tab-scoped), sent as
  `Authorization: Bearer` (REST) and `?token=` (WS, which cannot set headers). A 401 or WS close
  4401 clears it and shows the token gate.
- Built `index.html` carries a strict CSP (`default-src 'none'`, `connect-src` same-origin and
  loopback WS only). `referrer` is `no-referrer`.
- No third-party origins at runtime (fonts and code are bundled).
- Secrets: the API only carries fingerprints (`fp:…`); the UI never asks for more.

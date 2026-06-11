# organ-ae-adapters-feedback-adapter

A **pure decision organ** extracted from discovery-engine's
`app/services/ae_adapters/feedback_adapter.py` (always-fed Task 1.1c).

It decides which unactioned user-feedback interviews are *actionable* and how
each should be routed — a code bug to the **Dev** persona
(`persona_project_id=19`), a data gap or feature request to the **Sam / Product**
persona (`persona_project_id=11`).

```
decide(state, context) -> {"output", "rationale", "self_metric"}
```

## Contract

The orchestrator pure-organ protocol (see `orchestrator/CONTRACT.md`):

| Property | Guarantee |
|----------|-----------|
| **Pure** | No DB, network, filesystem, env reads, or clock. Every input arrives via `state` / `context`. |
| **Deterministic** | Same `(state, context)` always yields the same result. |
| **Fail-safe** | Never raises. Bad/empty input returns a valid structure with low `confidence`. |
| **Stdlib-only** | Imports nothing outside the Python standard library. |
| **Self-reporting** | `self_metric.confidence` is a float in `[0.0, 1.0]`. |

The live adapter queries the `Interview`/`Project` tables under `unscoped()`.
This organ consumes the **result** of that query — pre-fetched interview rows —
and decides what to feed. The DB query itself (feedback theme packs, status
filter, limit) stays in the live spine.

## Input — `state`

| key | type | required | meaning |
|-----|------|----------|---------|
| `interviews` | array | yes | Pre-fetched, feedback-themed interview rows. |

Each interview row:

```json
{
  "id":          101,
  "tenant_id":   6,
  "summary":     "The export button crashes with an error",
  "key_facts":   [{"theme": "bug_description", "fact": "..."}],
  "has_user":    true,
  "user_email":  "alice@acme.com",
  "started_at":  "2026-06-09T08:30:00"
}
```

`context` is accepted for orchestrator-contract compatibility but no config
keys are consumed today.

## Output — `output`

| key | type | meaning |
|-----|------|---------|
| `candidates` | array | Ranked directive dicts `{directive, persona_project_id, tenant_id, correlation_id, requires_worker_type}`. |
| `skipped` | array | `{interview_id, reason}` for each held row. |

Skip reasons: `already_actioned`, `anonymous`, `no_description`, `malformed_row`.

## Decision logic (faithful to the live wire)

1. **Skip** an interview that is already actioned (a `key_facts` entry with
   `theme == "action_taken"`), anonymous (no user *and* no email), or has no
   derivable description.
2. **Description** is `summary` when present, else the `fact` of the first
   `key_facts` entry with `theme == "bug_description"`.
3. **Classify**: bug keywords win first (`error`, `broken`, `crash`,
   `traceback`, …), then data-gap / feature keywords (`missing`, `can't find`,
   `would like`, …), else `feature`.
4. **Route**: a bug → Dev (`19`) with the engineering directive; everything
   else → Sam (`11`) with the product directive.
5. A user email ending in `.internal` is suppressed (the bug directive then
   renders `(anonymous)`); this is distinct from the *anonymous skip*, which
   only fires with neither a user nor any email.
6. `correlation_id = f"feedback-{interview_id}"` for dedup.
7. Rank `started_at` DESC (newest feedback first); rows with no `started_at`
   sort last, deterministically.

## Connection-standard ports

`ports.json` declares the organ's `inputs` (top-level `state` keys `decide()`
reads) and `outputs` (top-level keys it writes under `output`), each typed
against the vocabulary in `types.json`. `check_ports.py` asserts in CI that
the file parses, every type is in the vocabulary, and `decide()` reads/writes
exactly the declared names.

> **Note:** `types.json` is a **local mirror** of the orchestrator connection
> standard. At authoring time the canonical vocabulary at
> `Data-Flow-Advisory/orchestrator@feat/drift-gate/types.json` was unreachable
> (HTTP 404 / no read access), so a conservative JSON-primitive vocabulary was
> vendored to keep the conformance check self-contained and green. **Reconcile
> the type names with the canonical `types.json` once it is readable** — update
> `types.json` and `ports.json` in lockstep if a name differs.

## Usage

```bash
# Library
python -c "from organ import decide; print(decide({'interviews': []}, {}))"

# CLI — reads {state, context} JSON on stdin, writes the report to stdout
python organ.py < samples/two_routed_ranked.json
```

## Tests

```bash
python -m pytest test_organ.py -v   # 29 tests
python test_organ.py                # same suite, no pytest needed
python check_ports.py               # connection-standard port check
```

CI (`.github/workflows/conformance.yml`) runs the suite on Python 3.10–3.12,
checks the signature / fail-safe / determinism / stdlib-only invariants,
validates the ports, and exercises the organ against every sample.

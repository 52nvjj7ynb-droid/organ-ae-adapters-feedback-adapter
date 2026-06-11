#!/usr/bin/env python3
"""Feedback source adapter — pure decision organ.

A pure, stdlib-only decision organ extracted from discovery-engine's
``app/services/ae_adapters/feedback_adapter.py`` (always-fed Task 1.1c).

CONTRACT (orchestrator pure-organ protocol — orchestrator/CONTRACT.md)
----------------------------------------------------------------------
    decide(state, context) -> {"output", "rationale", "self_metric"}

  * Pure: no DB, no network, no filesystem, no env reads, no clock — every
    input arrives via ``state`` / ``context``. (The live adapter queries the
    ``Interview``/``Project`` tables under ``unscoped()``; this organ consumes
    the *result* of that query — pre-fetched interview rows — and decides what
    to feed.)
  * Deterministic: same (state, context) always yields the same result.
  * Fail-safe: never raises. Bad/empty input returns a valid structure with a
    low ``confidence`` and an explanatory ``rationale``.
  * Stdlib-only: imports nothing outside the Python standard library.
  * ``self_metric.confidence`` is a float in ``[0.0, 1.0]``.

WHAT THIS ORGAN DECIDES
-----------------------
Which unactioned user-feedback interviews are *actionable* and how each should
be routed: a code bug becomes a directive for the Dev persona
(``persona_project_id=19``); a data gap or feature request becomes a directive
for the Sam / Product persona (``persona_project_id=11``).

Faithful to the live wire's invariants:

  * An interview is **skipped** when it has already been actioned (a
    ``key_facts`` entry with ``theme == "action_taken"``), when it is
    anonymous (no user *and* no email), or when no description can be derived.
  * Description is ``summary`` when present, else the ``fact`` of the first
    ``key_facts`` entry with ``theme == "bug_description"``.
  * Classification is keyword-driven: bug keywords win first, then data-gap /
    feature keywords, else ``feature`` (→ Sam).
  * A user email ending in ``.internal`` is treated as no email (the bug
    directive then renders ``(anonymous)``); the *anonymous skip* itself only
    fires when there is neither a user nor any email.
  * Each actionable interview becomes one candidate with the stable
    ``correlation_id`` ``f"feedback-{interview_id}"`` for dedup.
  * Candidates are ranked ``started_at`` DESC (newer feedback first); rows with
    no ``started_at`` sort last, deterministically.

The DB query (which interviews to fetch — feedback theme packs, status filter,
limit, ``unscoped()``) stays in the live spine; this organ scores the rows it
is handed.

The CLI (``python organ.py < input.json``) reads ``{state, context}`` on stdin
(or ``$ORGAN_INPUT``) and writes ``{output, rationale, self_metric}`` to
stdout, so the orchestrator can shell out to it like any other organ.
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

# Dev and Sam persona_project_ids on the DataFlow Advisory tenant — verbatim
# from the live adapter.
DEV_PERSONA_PROJECT_ID = 19
SAM_PERSONA_PROJECT_ID = 11  # Head of Product

# Keywords for classification (case-insensitive) — verbatim from the live
# adapter's BUG_KEYWORDS / DATA_GAP_KEYWORDS frozensets.
BUG_KEYWORDS = frozenset({
    "error", "broken", "crash", "fail", "bug", "issue", "not working",
    "doesn't work", "won't", "exception", "traceback",
})
DATA_GAP_KEYWORDS = frozenset({
    "missing", "can't find", "where is", "how do i", "need", "would like",
    "should", "would be nice", "feature",
})


# ---------------------------------------------------------------------------
# Pure helpers — no IO, deterministic, testable in isolation. Faithful ports
# of the live adapter's module-level helpers.
# ---------------------------------------------------------------------------

def classify_feedback(description: str) -> str:
    """Classify feedback as ``'bug'``, ``'data_gap'``, or ``'feature'``.

    Byte-faithful port of ``_classify_feedback``: bug keywords are checked
    first (higher priority), then data-gap / feature keywords, else
    ``'feature'``.
    """
    text_lower = (description or "").lower()
    if any(kw in text_lower for kw in BUG_KEYWORDS):
        return "bug"
    if any(kw in text_lower for kw in DATA_GAP_KEYWORDS):
        return "data_gap"
    return "feature"


def build_bug_directive(description: str, user_email: Any, interview_id: Any) -> str:
    """Build the directive for a code bug — byte-faithful to ``_build_bug_directive``.

    Note the live wire's quirk: the trailing ``PATCH .../{interview_id}/...``
    sentence is a plain (non-f) string literal, so ``{interview_id}`` is emitted
    *literally*. This port preserves that exactly.
    """
    desc_snippet = description[:200] if description else "(no description)"
    return (
        f"Engineering — Dev: Investigate and fix user feedback bug.\n\n"
        f"Feedback text: {desc_snippet}\n"
        f"User email: {user_email or '(anonymous)'}\n"
        f"Interview ID: {interview_id}\n\n"
        "Investigate the root cause. If confirmed as a code bug, fix it. "
        "Branch + PR. Use PATCH /api/v1/feedback/{interview_id}/status when done."
    )


def build_data_gap_directive(description: str) -> str:
    """Build the directive for a data gap / feature — faithful to ``_build_data_gap_directive``."""
    desc_snippet = description[:200] if description else "(no description)"
    return (
        f"Product — Sam: Respond to user feedback request.\n\n"
        f"Feedback: {desc_snippet}\n\n"
        "Propose what data or feature would address this. Create a "
        "PendingWidgetAction(action_type=data_request) for the user if appropriate."
    )


def has_action_taken(key_facts: Any) -> bool:
    """True when ``key_facts`` carries a ``theme == "action_taken"`` entry.

    Faithful port of ``_has_action_taken`` — a non-list ``key_facts`` is
    treated as "not actioned".
    """
    if not isinstance(key_facts, list):
        return False
    for fact in key_facts:
        if isinstance(fact, dict) and fact.get("theme") == "action_taken":
            return True
    return False


def _derive_description(summary: Any, key_facts: Any) -> str:
    """``summary`` when present, else the first ``bug_description`` fact text."""
    description = summary or ""
    if not description and isinstance(key_facts, list):
        for fact in key_facts:
            if isinstance(fact, dict) and fact.get("theme") == "bug_description":
                description = fact.get("fact", "") or ""
                break
    return description


def _resolve_email(has_user: bool, user_email: Any) -> Optional[str]:
    """Resolve the email used in a bug directive.

    Mirrors the live wire: when the interview has a user, an email ending in
    ``.internal`` is suppressed to ``None`` (synthetic internal account). The
    *anonymous skip* (handled in ``decide``) is a separate, earlier check.
    """
    if has_user:
        if user_email and str(user_email).endswith(".internal"):
            return None
        return user_email
    return user_email


# ---------------------------------------------------------------------------
# The decision — the pure organ entry point.
# ---------------------------------------------------------------------------

def _empty_report() -> Dict[str, Any]:
    return {
        "output": {"candidates": [], "skipped": []},
        "rationale": "",
        "self_metric": {
            "confidence": 0.0,
            "rows_considered": 0,
            "candidates_fed": 0,
            "rows_skipped": 0,
            "decision": "hold",
        },
    }


def decide(state: Optional[Dict[str, Any]],
           context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Decide which feedback interviews to feed, and to whom.

    The canonical pure-organ contract function: ``decide(state, context)``.

    ``state`` keys (all optional; defensive defaults applied):
      - ``interviews`` (list) — pre-fetched, feedback-themed interview rows,
        each shaped like::

            {
              "id":          int,
              "tenant_id":   int | None,
              "summary":     str | None,
              "key_facts":   list[dict] | None,   # [{"theme": str, "fact": str}]
              "has_user":    bool,                 # whether the interview has a user
              "user_email":  str | None,           # iv.user.email or iv.user_email
              "started_at":  ISO str | None,        # ranking key (newer first)
            }

    ``context`` keys (all optional): none are consumed today — kept for
    signature compatibility with the orchestrator contract.

    Returns ``{output, rationale, self_metric}``. Never raises. ``output``
    carries:
      - ``candidates`` — ranked list of directive dicts, each
        ``{directive, persona_project_id, tenant_id, correlation_id,
        requires_worker_type}`` (the standard always-fed candidate contract).
      - ``skipped`` — ``{interview_id, reason}`` for each held row, so the
        caller can see what was held and why.
    """
    report = _empty_report()
    try:
        if not isinstance(state, dict):
            state = {}
        if not isinstance(context, dict):
            context = {}

        rows = state.get("interviews", [])
        if not isinstance(rows, list):
            rows = []

        candidates: List[Dict[str, Any]] = []
        skipped: List[Dict[str, Any]] = []

        for row in rows:
            if not isinstance(row, dict):
                skipped.append({"interview_id": None, "reason": "malformed_row"})
                continue

            interview_id = row.get("id")
            key_facts = row.get("key_facts")

            # Skip if already actioned.
            if has_action_taken(key_facts):
                skipped.append({"interview_id": interview_id, "reason": "already_actioned"})
                continue

            has_user = bool(row.get("has_user"))
            raw_email = row.get("user_email")

            # Skip anonymous feedback (no user AND no email).
            if not has_user and not raw_email:
                skipped.append({"interview_id": interview_id, "reason": "anonymous"})
                continue

            # Derive a description; skip if none.
            description = _derive_description(row.get("summary"), key_facts)
            if not description:
                skipped.append({"interview_id": interview_id, "reason": "no_description"})
                continue

            classification = classify_feedback(description)
            user_email = _resolve_email(has_user, raw_email)

            if classification == "bug":
                directive = build_bug_directive(description, user_email, interview_id)
                persona_project_id = DEV_PERSONA_PROJECT_ID
            else:  # data_gap or feature
                directive = build_data_gap_directive(description)
                persona_project_id = SAM_PERSONA_PROJECT_ID

            candidates.append({
                "directive": directive,
                "persona_project_id": persona_project_id,
                "tenant_id": row.get("tenant_id"),
                "correlation_id": f"feedback-{interview_id}",
                "requires_worker_type": None,
                # Internal sort key — stripped before returning.
                "_started_at": str(row.get("started_at") or ""),
            })

        # Rank: started_at DESC (newer first). ``sorted`` is stable, so rows
        # tying on started_at (incl. the empty-string "missing" bucket) keep
        # their input order — deterministic. Empty strings sort last under DESC.
        candidates.sort(key=lambda c: c["_started_at"], reverse=True)

        for c in candidates:
            c.pop("_started_at", None)

        report["output"]["candidates"] = candidates
        report["output"]["skipped"] = skipped
        report["self_metric"]["rows_considered"] = len(rows)
        report["self_metric"]["candidates_fed"] = len(candidates)
        report["self_metric"]["rows_skipped"] = len(skipped)

        if not rows:
            report["rationale"] = "No interviews supplied; nothing to feed."
            report["self_metric"].update({"confidence": 0.9, "decision": "hold_no_rows"})
        elif candidates:
            bugs = sum(1 for c in candidates if c["persona_project_id"] == DEV_PERSONA_PROJECT_ID)
            product = len(candidates) - bugs
            report["rationale"] = (
                f"Fed {len(candidates)} feedback item(s): {bugs} bug(s) to Dev "
                f"(persona_project_id={DEV_PERSONA_PROJECT_ID}), {product} data-gap/feature "
                f"item(s) to Sam (persona_project_id={SAM_PERSONA_PROJECT_ID}); "
                f"{len(skipped)} row(s) skipped; ranked newest-first."
            )
            report["self_metric"].update({"confidence": 0.95, "decision": "feed"})
        else:
            report["rationale"] = (
                f"No actionable feedback among {len(rows)} interview(s); all were "
                "already actioned, anonymous, or had no description."
            )
            report["self_metric"].update({"confidence": 0.9, "decision": "skip_none_actionable"})

        return report

    except Exception as exc:  # fail-safe — a broken decision must never raise.
        return {
            "output": {"candidates": [], "skipped": []},
            "rationale": f"decide() failed open: {exc}",
            "self_metric": {
                "confidence": 0.0,
                "rows_considered": 0,
                "candidates_fed": 0,
                "rows_skipped": 0,
                "decision": "error",
                "error": str(exc),
            },
        }


# Backward-compatible alias mirroring the live adapter's verb.
get_candidates = decide


# ---------------------------------------------------------------------------
# CLI adapter — stdin JSON in, stdout JSON out. Not part of the pure contract.
# ---------------------------------------------------------------------------

def _read_input() -> Dict[str, Any]:
    text = sys.stdin.read()
    if not text.strip():
        import os
        text = os.getenv("ORGAN_INPUT", "{}")
    data = json.loads(text)
    return data if isinstance(data, dict) else {}


def main() -> int:
    try:
        data = _read_input()
        result = decide(data.get("state") or {}, data.get("context") or {})
        json.dump(result, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 0
    except Exception as exc:
        json.dump({
            "output": {"candidates": [], "skipped": []},
            "rationale": f"CLI fatal error: {exc}",
            "self_metric": {"confidence": 0.0, "decision": "error", "error": str(exc)},
        }, sys.stdout, indent=2)
        sys.stdout.write("\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())

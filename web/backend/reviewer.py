#!/usr/bin/env python3
"""
reviewer.py — Series 7 Reviewer Agent (Assist MVP).

One batched Gemini call per review-mode job. The agent perceives each
candidate's transcript excerpt, hook/title, duration, scores, scene
tags/rubric and signals, plus a taste summary built from the human's
own past review_decision rows in feedback.jsonl, and returns a
structured verdict per candidate:

    {verdict: "approve"|"reject", confidence: 0-1, reason,
     suggested_rank, gate, needs_your_eye, pre_selected}

`confidence` is approval confidence — how sure the agent is that the
candidate is worth rendering (NOT confidence in a reject). The gate:

    confidence >= 0.80  -> gate "approve"        (pre-ticked)
    confidence <= 0.30  -> gate "reject"         (unticked)
    otherwise           -> gate "needs_your_eye" (unticked, flagged)

HARD GATE: the agent only *recommends*. It never renders and NEVER
publishes. Even in "auto" mode the job still parks in
awaiting_selection with the high-confidence picks pre-selected; the
human's Render click is always required, and publishing stays on the
existing per-clip human click.

Fail-soft everywhere: no GEMINI_API_KEY -> llm.NotConfiguredError
(caller stores agent_status="not_configured"); any other failure ->
llm.LLMError (caller stores "error", verdicts null, job parks
normally). Parsing is defensive: fences, prose around the JSON,
partial arrays, bad types clamped — a candidate the model skipped or
mangled simply gets no verdict.

Deviation from the Series 7 plan: no keyframes in this MVP. The
FrameSampler frames are not persisted per candidate and llm.py's
generateContent helper is text-only; wiring vision would need source
frame extraction + a multimodal payload path. The visual signals
(expression energy, scene cuts) already ride along as numbers.

Factory P1: candidates now carry deterministic sub_scores
(hook/emotion/clarity/shareability) and start/mid/end keyframes are
available from the backend keyframes endpoints (cached on disk).
The sub-scores ride along in the prompt below; keyframe paths are
included when a candidate already carries them, but the frames
themselves are still NOT sent to the model (text-only helper) —
they serve the human review screen until a vision path exists.
"""
from __future__ import annotations

import json
import re
from collections import Counter

import llm

APPROVE_THRESHOLD = 0.80
REJECT_THRESHOLD = 0.30

MODES = ("off", "assist", "auto")


def gate_for(confidence: float) -> str:
    """The confidence gate. Pure; thresholds are module constants."""
    try:
        conf = float(confidence)
    except (TypeError, ValueError):
        return "needs_your_eye"
    if conf >= APPROVE_THRESHOLD:
        return "approve"
    if conf <= REJECT_THRESHOLD:
        return "reject"
    return "needs_your_eye"


def _clamp_confidence(value) -> float | None:
    """Coerce a model-supplied confidence to 0-1, or None if unusable.

    Accepts numbers and numeric strings. A value clearly on the 0-100
    scale (> 5, <= 100) is read as a percent; anything else out of
    range clamps (1.7 -> 1.0, -0.5 -> 0.0)."""
    try:
        conf = float(value)
    except (TypeError, ValueError):
        return None
    if conf != conf:  # NaN
        return None
    if 5 < conf <= 100:
        conf = conf / 100.0
    return round(max(0.0, min(1.0, conf)), 3)


def _parse_rank(value, count: int) -> int | None:
    try:
        rank = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    if rank < 1:
        return None
    return min(rank, max(count, 1))


def parse_verdicts(raw: str, wanted_ids: set) -> dict:
    """Parse the model's answer into {candidate_id: verdict-dict}.

    Never raises: garbage in -> {} out. Unknown/duplicate ids are
    dropped; a missing/invalid verdict is derived from confidence
    (>= 0.5 approve, else reject); a missing/invalid confidence
    becomes 0.5 (needs_your_eye — the agent abstains rather than
    guessing); a missing rank is filled in by confidence order.
    """
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    data = None
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError):
        # Prose around the payload: try the outermost [...] / {...}.
        for opener, closer in (("[", "]"), ("{", "}")):
            start, end = text.find(opener), text.rfind(closer)
            if 0 <= start < end:
                try:
                    data = json.loads(text[start:end + 1])
                    break
                except (json.JSONDecodeError, ValueError):
                    continue
    if isinstance(data, dict):
        data = data.get("verdicts") or data.get("candidates") or []
    if not isinstance(data, list):
        return {}

    verdicts: dict = {}
    for entry in data:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("id", entry.get("candidate_id", "")))
        if cid not in wanted_ids or cid in verdicts:
            continue
        confidence = _clamp_confidence(entry.get("confidence"))
        if confidence is None:
            confidence = 0.5
        verdict = str(entry.get("verdict") or "").strip().lower()
        if verdict not in ("approve", "reject"):
            verdict = "approve" if confidence >= 0.5 else "reject"
        reason = " ".join(str(entry.get("reason") or "").split())[:200]
        gate = gate_for(confidence)
        verdicts[cid] = {
            "verdict": verdict,
            "confidence": confidence,
            "reason": reason,
            "suggested_rank": _parse_rank(
                entry.get("suggested_rank", entry.get("rank")),
                len(wanted_ids)),
            "gate": gate,
            "needs_your_eye": gate == "needs_your_eye",
            # Pre-tick ONLY high-confidence approves. The human can
            # untick anything; rendering still needs their click.
            "pre_selected": gate == "approve",
        }
    # Fill missing ranks by confidence order (best first), continuing
    # after the highest rank the model actually gave.
    missing = [cid for cid, v in verdicts.items()
               if v["suggested_rank"] is None]
    if missing:
        used = [v["suggested_rank"] for v in verdicts.values()
                if v["suggested_rank"] is not None]
        next_rank = (max(used) + 1) if used else 1
        for cid in sorted(missing,
                          key=lambda c: -verdicts[c]["confidence"]):
            verdicts[cid]["suggested_rank"] = next_rank
            next_rank += 1
    return verdicts


# ── Taste memory: the human's own past picks, summarised ────────────────────

def build_taste_summary(rows: list, max_examples: int = 4) -> str:
    """Summarise review_decision rows (the human's labelled picks and
    rejects) into a compact prompt block. Empty history -> an honest
    "generic taste" line, never invented preferences."""
    picked, rejected = [], []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("type") != "review_decision":
            continue
        (picked if row.get("selected") else rejected).append(row)
    if not picked and not rejected:
        return ("No labelled examples yet — the user has not reviewed "
                "candidates before, so use general standalone-short "
                "judgement and be conservative with high confidence.")

    def _features(row):
        feats = row.get("features")
        return feats if isinstance(feats, dict) else {}

    def _categories(group):
        counts = Counter()
        for row in group:
            tags = _features(row).get("tags") or {}
            if isinstance(tags, dict) and tags.get("category"):
                counts[str(tags["category"])] += 1
        return counts

    def _avg_final(group):
        vals = []
        for row in group:
            try:
                vals.append(float(_features(row)["final_score"]))
            except (KeyError, TypeError, ValueError):
                continue
        return round(sum(vals) / len(vals), 1) if vals else None

    def _examples(group):
        hooks = []
        for row in reversed(group):  # most recent first
            hook = str(_features(row).get("hook_title") or "").strip()
            if hook:
                hooks.append(hook[:90])
            if len(hooks) >= max_examples:
                break
        return hooks

    lines = [
        f"The user has labelled {len(picked) + len(rejected)} candidates "
        f"in past reviews: picked {len(picked)}, rejected {len(rejected)}.",
    ]
    picked_cats, rejected_cats = _categories(picked), _categories(rejected)
    if picked_cats:
        lines.append("Categories they pick: " + ", ".join(
            f"{name} x{n}" for name, n in picked_cats.most_common()))
    if rejected_cats:
        lines.append("Categories they reject: " + ", ".join(
            f"{name} x{n}" for name, n in rejected_cats.most_common()))
    picked_avg, rejected_avg = _avg_final(picked), _avg_final(rejected)
    if picked_avg is not None and rejected_avg is not None:
        lines.append(
            f"Average final_score of picks {picked_avg} vs rejects "
            f"{rejected_avg} (0-100 scale).")
    for hook in _examples(picked):
        lines.append(f'Picked before: "{hook}"')
    for hook in _examples(rejected):
        lines.append(f'Rejected before: "{hook}"')
    lines.append("Judge like this user, not like a generic viewer.")
    return "\n".join(lines)[:2000]


# ── The batched call ─────────────────────────────────────────────────────────

_PROMPT_TEMPLATE = """You are the reviewer agent for a short-form clip tool. A longer video was scored into clip candidates; the user asked for about __WANTED__ clips. For EVERY candidate decide whether it is worth rendering as a standalone YouTube Short / Reel.

Source video: __SOURCE__
Focus: __FOCUS__

The user's taste (from their own past picks and rejects):
__TASTE__

Candidates:
__ITEMS__

Rules:
- "confidence" is your approval confidence: how sure you are the candidate IS worth rendering, 0.0-1.0. Use >= 0.80 only for clear picks, <= 0.30 for clear rejects; put genuinely uncertain ones in between.
- "verdict": "approve" if confidence >= 0.5, else "reject".
- Judge the transcript and signals given; a punchline cut off mid-word, a hook with no payoff, or a moment that needs the full video to make sense should be rejected.
- Prefer roughly the best __WANTED__ candidates; do not approve everything.

Reply with ONLY a JSON array — no markdown fences, no commentary — one object per candidate, each with exactly these keys:
- "id": the candidate id, copied exactly
- "verdict": "approve" or "reject"
- "confidence": number 0.0-1.0 as defined above
- "reason": at most 18 words, plain language, why
- "suggested_rank": integer rank among ALL candidates, 1 = render first
"""


def _candidate_block(cand: dict) -> str:
    tags = cand.get("tags") or {}
    rubric = tags.get("rubric") or {}
    signals = cand.get("signals") or {}
    bits = [
        f"[{cand.get('candidate_id')}] Hook: "
        f"{(cand.get('hook_title') or '')[:140]}",
        f"Duration: {cand.get('duration')}s | base_score: "
        f"{cand.get('base_score')} | final_score: {cand.get('final_score')}",
    ]
    if tags:
        bits.append(
            f"Scene tag: {tags.get('category')} ({tags.get('score')})"
            + (f" — {tags.get('reason')}" if tags.get("reason") else ""))
    graded = {k: rubric[k] for k in ("hook", "standalone", "payoff", "replay")
              if rubric.get(k) is not None}
    if graded:
        bits.append("Rubric 0-100: " + ", ".join(
            f"{k}={v}" for k, v in graded.items()))
    sig = []
    if signals.get("reaction") is not None:
        sig.append(f"reaction_spike={bool(signals['reaction'])}")
    if signals.get("replay_heat") is not None:
        sig.append(f"replay_heat={signals['replay_heat']}")
    if signals.get("scene_cuts_per_min") is not None:
        sig.append(f"scene_cuts_per_min={signals['scene_cuts_per_min']}")
    if signals.get("expression") is not None:
        sig.append(f"expression_energy={signals['expression']}")
    if sig:
        bits.append("Signals: " + ", ".join(sig))
    sub = cand.get("sub_scores") or {}
    graded_sub = {k: sub[k] for k in
                  ("hook", "emotion", "clarity", "shareability")
                  if sub.get(k) is not None}
    if graded_sub:
        bits.append("Sub-scores 0-100 (deterministic scorer): " + ", ".join(
            f"{k}={v}" for k, v in graded_sub.items()))
    keyframes = cand.get("keyframes") or []
    if keyframes:
        # Paths only — the model cannot see the frames (text-only
        # helper); recorded so the context is complete for a future
        # vision path. Never affects the gate by itself.
        bits.append("Keyframes (start/mid/end, not visible to you): "
                    + ", ".join(str(k) for k in keyframes[:3]))
    excerpt = cand.get("_excerpt_full") or cand.get("excerpt") or ""
    bits.append(f"Said: {excerpt[:600]}")
    return "\n".join(bits)


def build_prompt(candidates: list, source_title: str = "",
                 taste_summary: str = "", focus: str = "mixed",
                 wanted: int | None = None) -> str:
    return (
        _PROMPT_TEMPLATE
        .replace("__SOURCE__", (source_title or "untitled video")[:200])
        .replace("__FOCUS__", str(focus or "mixed")[:40])
        .replace("__WANTED__", str(wanted or max(1, len(candidates) // 3)))
        .replace("__TASTE__", taste_summary or build_taste_summary([]))
        .replace("__ITEMS__", "\n\n".join(
            _candidate_block(c) for c in candidates))
    )


def review_candidates(candidates: list, source_title: str = "",
                      taste_rows: list | None = None,
                      focus: str = "mixed",
                      wanted: int | None = None) -> dict:
    """One batched Gemini call -> {candidate_id: verdict-dict}.

    Raises llm.NotConfiguredError when GEMINI_API_KEY is unset and
    llm.LLMError on any other failure (including an answer with zero
    usable verdicts). Callers fail soft: verdicts null, job parks
    normally. A partial answer is fine — skipped candidates are
    simply absent from the result.
    """
    if not llm.configured():
        raise llm.NotConfiguredError(llm.NOT_CONFIGURED_HINT)
    if not candidates:
        return {}
    prompt = build_prompt(
        candidates, source_title=source_title,
        taste_summary=build_taste_summary(taste_rows or []),
        focus=focus, wanted=wanted)
    raw = llm.generate_json_text(prompt)
    verdicts = parse_verdicts(
        raw, {str(c["candidate_id"]) for c in candidates})
    if not verdicts:
        raise llm.LLMError("Reviewer returned no usable verdicts")
    return verdicts


# ── Report card: agent vs human agreement ────────────────────────────────────

def agreement_report(rows: list) -> dict:
    """Agent-vs-human agreement from agent_decision feedback rows.

    A row agrees when the gate said approve and the human selected
    it, or the gate said reject and the human left it unselected.
    needs_your_eye rows are abstentions: counted, but excluded from
    the rate. Empty history -> agreement_rate None (clean empty
    state, never an invented 0% or 100%)."""
    total = agreed = decided = 0
    approve_total = approve_agreed = 0
    reject_total = reject_agreed = 0
    needs_eye = 0
    for row in rows or []:
        if not isinstance(row, dict) or row.get("type") != "agent_decision":
            continue
        agent = row.get("agent") or {}
        if not isinstance(agent, dict):
            continue
        gate = agent.get("gate") or gate_for(agent.get("confidence"))
        selected = bool(row.get("selected"))
        total += 1
        if gate == "approve":
            decided += 1
            approve_total += 1
            if selected:
                agreed += 1
                approve_agreed += 1
        elif gate == "reject":
            decided += 1
            reject_total += 1
            if not selected:
                agreed += 1
                reject_agreed += 1
        else:
            needs_eye += 1
    return {
        "total": total,
        "decided": decided,
        "agreed": agreed,
        "agreement_rate": (round(agreed / decided, 3) if decided else None),
        "approve_total": approve_total,
        "approve_agreed": approve_agreed,
        "reject_total": reject_total,
        "reject_agreed": reject_agreed,
        "needs_your_eye_total": needs_eye,
    }

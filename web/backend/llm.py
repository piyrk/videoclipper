#!/usr/bin/env python3
"""
llm.py — LLM provider layer for the Universal Clipper web backend (Series 2).

One provider today: Google Gemini, called with stdlib urllib only — no new
dependencies. Configuration is entirely by environment:

    GEMINI_API_KEY     required; without it the feature reports
                       "not configured" instead of failing
    CLIPPER_LLM_MODEL  optional model id (default "gemini-2.0-flash")

The public surface is deliberately tiny — configured(),
generate_clip_text(), (Series 5) tag_candidates() and (Series 7)
generate_json_text() for the reviewer agent — so a second
provider can slot in behind the same functions later. Every failure is
raised as LLMError (or the NotConfiguredError subclass); callers convert
it into a stored per-clip state, never a crashed request.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

DEFAULT_MODEL = "gemini-2.0-flash"
_API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_TIMEOUT_SECONDS = 60

NOT_CONFIGURED_HINT = (
    "Set the GEMINI_API_KEY environment variable for the backend "
    "(a free key from Google AI Studio), then restart it."
)


class LLMError(Exception):
    """The provider call failed, or its answer could not be used."""


class NotConfiguredError(LLMError):
    """No API key configured — the UI shows NOT_CONFIGURED_HINT."""


def configured() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY"))


def _model() -> str:
    return os.environ.get("CLIPPER_LLM_MODEL") or DEFAULT_MODEL


_PROMPT_TEMPLATE = """You write metadata for a YouTube Short / Instagram Reel that was cut from a longer video.

Source video: __SOURCE__
Clip hook (the clip's opening words): __HOOK__
What is actually said in the clip:
\"\"\"__EXCERPT__\"\"\"

Reply with ONLY a JSON object — no markdown fences, no commentary — with exactly these keys:
- "title": one punchy, hook-style title, at most 70 characters, honest about the content, no surrounding quotes
- "description": 2-3 short lines describing the clip and inviting a comment or a follow
- "hashtags": an array of 5 to 8 relevant hashtags, each a single plain word WITHOUT the # symbol and without duplicates
"""


def _post_generate_content(prompt: str) -> str:
    """POST one generateContent call; return the model's text part.

    Kept as its own function so tests can monkeypatch this HTTP layer
    instead of the whole module.
    """
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise NotConfiguredError(NOT_CONFIGURED_HINT)
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
            "responseMimeType": "application/json",
        },
    }
    req = urllib.request.Request(
        _API_URL.format(model=_model()),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT_SECONDS) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise LLMError(f"Gemini HTTP {exc.code}: {detail or exc.reason}") from exc
    except LLMError:
        raise
    except Exception as exc:
        raise LLMError(f"Gemini request failed: {exc}") from exc
    try:
        return body["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("Gemini response had no text part") from exc


def generate_json_text(prompt: str) -> str:
    """One generateContent call returning the model's raw text.

    Series 7: the reviewer agent's seam onto the same HTTP layer
    (same key, same model, same errors) without duplicating it.
    Raises NotConfiguredError / LLMError exactly like the other
    public functions."""
    if not configured():
        raise NotConfiguredError(NOT_CONFIGURED_HINT)
    return _post_generate_content(prompt)


def _parse_clip_text(raw: str) -> dict:
    """Parse the model's answer defensively into
    {title, description, hashtags}. Raises LLMError on anything unusable."""
    text = (raw or "").strip()
    # Models occasionally wrap JSON in a ``` fence despite the mime type.
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"Model did not return valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("Model JSON was not an object")

    title = str(data.get("title") or "").strip().strip('"')
    description = str(data.get("description") or "").strip()
    raw_tags = data.get("hashtags") or []
    if isinstance(raw_tags, str):
        raw_tags = re.split(r"[,\s]+", raw_tags)
    hashtags: list[str] = []
    seen: set[str] = set()
    for tag in raw_tags:
        cleaned = re.sub(r"[^A-Za-z0-9_]", "", str(tag).lstrip("#"))
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            hashtags.append(cleaned)

    if not title:
        raise LLMError("Model returned an empty title")
    return {
        "title": title[:70],
        "description": description[:500],
        "hashtags": hashtags[:8],
    }


def generate_clip_text(hook_title: str, transcript_excerpt: str,
                       source_title: str = "") -> dict:
    """Generate {title, description, hashtags} for one clip.

    Raises NotConfiguredError when no key is set and LLMError on any other
    failure — it never returns partial junk.
    """
    if not configured():
        raise NotConfiguredError(NOT_CONFIGURED_HINT)
    prompt = (
        _PROMPT_TEMPLATE
        .replace("__SOURCE__", (source_title or "untitled video")[:200])
        .replace("__HOOK__", (hook_title or "")[:200])
        .replace("__EXCERPT__", (transcript_excerpt or hook_title or "")[:2000])
    )
    return _parse_clip_text(_post_generate_content(prompt))


# ── Series 5: scene tagging (one batched call for all candidates) ──────────

TAG_CATEGORIES = ("comedy", "emotional", "shocking", "insightful", "general")

_TAG_PROMPT_TEMPLATE = """You classify short video clip candidates cut from one longer video, so the best moments of each kind can be ranked and picked.

Source video: __SOURCE__

Candidates (id, opening words, then what is said):
__ITEMS__

For EVERY candidate, judge what kind of moment it mostly is and how strongly it fits that kind. Also grade it as a standalone short on four axes (the "rubric"):
- "hook": 0-100 — the pull of the first 3 seconds (would a scroller stop?)
- "standalone": 0-100 — makes complete sense without having seen the full video
- "payoff": 0-100 — a satisfying peak or ending inside the clip (punchline lands, point proven, reveal delivered)
- "replay": 0-100 — a viewer would rewatch it or share it
Reply with ONLY a JSON array — no markdown fences, no commentary — one object per candidate, each with exactly these keys:
- "id": the candidate id, copied exactly
- "category": one of "comedy", "emotional", "shocking", "insightful", "general" — "comedy" for jokes/punchlines/funny moments, "insightful" for teaching or a genuinely useful idea, "emotional" for heartfelt or moving moments, "shocking" for surprising reveals, "general" when none fits strongly
- "score": integer 0-100 — how strongly this candidate fits its chosen category (100 = a textbook example)
- "reason": at most 12 words, plain language, why
- "rubric": an object with exactly the keys "hook", "standalone", "payoff", "replay", each an integer 0-100 as defined above
"""

RUBRIC_AXES = ("hook", "standalone", "payoff", "replay")


def _parse_rubric(raw) -> dict | None:
    """Parse one candidate's rubric object into
    {hook, standalone, payoff, replay} with each axis an int 0-100 or
    None. Returns None when the model supplied nothing usable — the
    caller then treats the candidate as ungraded on the rubric."""
    if not isinstance(raw, dict):
        return None
    rubric: dict = {}
    usable = False
    for axis in RUBRIC_AXES:
        value = raw.get(axis)
        try:
            value = int(round(float(value)))
        except (TypeError, ValueError):
            value = None
        if value is not None:
            value = max(0, min(100, value))
            usable = True
        rubric[axis] = value
    return rubric if usable else None


def _parse_candidate_tags(raw: str, wanted_ids: set) -> dict:
    """Parse the tagging answer into {id: {category, score, reason}}.

    Defensive like _parse_clip_text: unknown categories collapse to
    "general", scores clamp to 0-100, unknown ids are dropped. Raises
    LLMError only when the answer is not a JSON array at all.

    Series 6: when the model also graded a candidate on the rubric, the
    tag dict gains a "rubric" key ({hook, standalone, payoff, replay},
    axes int 0-100 or None). The key is ABSENT when no usable rubric
    came back — older responses keep exactly their Series 5 shape.
    """
    text = (raw or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError(f"Model did not return valid JSON: {exc}") from exc
    if not isinstance(data, list):
        raise LLMError("Tagging response was not a JSON array")
    tags: dict = {}
    for entry in data:
        if not isinstance(entry, dict):
            continue
        cid = str(entry.get("id"))
        if cid not in wanted_ids or cid in tags:
            continue
        category = str(entry.get("category") or "general").strip().lower()
        if category not in TAG_CATEGORIES:
            category = "general"
        try:
            score = int(round(float(entry.get("score"))))
        except (TypeError, ValueError):
            score = 0
        reason_words = str(entry.get("reason") or "").split()
        tag = {
            "category": category,
            "score": max(0, min(100, score)),
            "reason": " ".join(reason_words[:12]),
        }
        rubric = _parse_rubric(entry.get("rubric"))
        if rubric is not None:
            tag["rubric"] = rubric
        tags[cid] = tag
    return tags


def tag_candidates(items: list, source_title: str = "") -> dict:
    """Classify clip candidates in ONE batched call.

    `items` is [{id, hook, excerpt}]. Returns {id: {category, score,
    reason}} — a candidate the model skipped is simply absent from the
    result (callers treat absent as untagged). Series 6: a tag dict may
    also carry "rubric" ({hook, standalone, payoff, replay}) when the
    model graded that candidate. Raises NotConfiguredError when no key
    is set and LLMError on any other failure.
    """
    if not configured():
        raise NotConfiguredError(NOT_CONFIGURED_HINT)
    if not items:
        return {}
    lines = []
    for it in items:
        lines.append(
            f"[{it['id']}] Hook: {(it.get('hook') or '')[:120]}\n"
            f"Said: {(it.get('excerpt') or '')[:600]}"
        )
    prompt = (
        _TAG_PROMPT_TEMPLATE
        .replace("__SOURCE__", (source_title or "untitled video")[:200])
        .replace("__ITEMS__", "\n\n".join(lines))
    )
    raw = _post_generate_content(prompt)
    return _parse_candidate_tags(raw, {str(it["id"]) for it in items})

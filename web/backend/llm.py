#!/usr/bin/env python3
"""
llm.py — LLM provider layer for the Universal Clipper web backend (Series 2).

One provider today: Google Gemini, called with stdlib urllib only — no new
dependencies. Configuration is entirely by environment:

    GEMINI_API_KEY     required; without it the feature reports
                       "not configured" instead of failing
    CLIPPER_LLM_MODEL  optional model id (default "gemini-2.0-flash")

The public surface is deliberately tiny — configured() and
generate_clip_text() — so a second provider can slot in behind the same
two functions later. Every failure is raised as LLMError (or the
NotConfiguredError subclass); callers convert it into a stored per-clip
state, never a crashed request.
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

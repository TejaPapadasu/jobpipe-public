"""Deterministic stand-in for Claude, used by --dry-run and tests. Makes no network calls."""

from __future__ import annotations

import json
import re
from typing import Callable

from jobpipe.llm.gateway import LLMError, RawResult

Handler = Callable[[str, dict], dict]


def _job_meta(prompt: str) -> dict:
    m = re.search(r"<job_meta>\s*(\{.*?\})\s*</job_meta>", prompt, re.S)
    return json.loads(m.group(1)) if m else {}


def mock_screen(prompt: str, schema: dict) -> dict:
    meta = _job_meta(prompt)
    title = str(meta.get("title", "")).lower()
    ai = any(k in title for k in ("ml", "machine learning", "ai", "llm", "applied scientist"))
    senior = any(k in title for k in ("senior", "staff", "principal", "lead", "manager"))
    fit = 45 if senior else 78 if ai else 66
    coverage = 0.6 if ai else 0.8
    return {
        "fit_score": fit,
        "must_haves": ["Python"],
        "matched": ["Python"],
        "missing": [],
        "base_resume_coverage": coverage,
        "flags": ["mock"],
        "seniority": "senior" if senior else ("internship" if "intern" in title else "new_grad_entry"),
        "role_type": ["ai_llm_engineer"] if ai else ["general_swe"],
        "job_type": "internship" if "intern" in title else "full_time",
        "timing_flags": [],
        "decision": "tailor" if ai else "base",
        "reason": "Mock screen for a dry run.",
    }


DEFAULT_HANDLERS: dict[str, Handler] = {"screen": mock_screen}


class MockBackend:
    name = "mock"

    def __init__(self, handlers: dict[str, Handler] | None = None) -> None:
        self.handlers = {**DEFAULT_HANDLERS, **(handlers or {})}
        self.calls: list[tuple[str, str]] = []

    def complete(self, *, system: str, prompt: str, schema: dict, model: str, effort: str, task: str) -> RawResult:
        self.calls.append((task, prompt))
        key = task.split(":")[0]
        handler = self.handlers.get(key)
        if handler is None:
            raise LLMError(f"mock backend has no handler for task '{task}'")
        return RawResult(data=handler(prompt, schema))

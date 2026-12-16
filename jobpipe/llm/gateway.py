"""The single interface to Claude. Every call is a tool-less pure function: prompt in, schema-checked JSON out.

Job descriptions are untrusted: they are wrapped in tags, the system prompt says they are data, the model has
no tools to act with, and the output must validate against a pydantic schema or the call fails.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from importlib import resources
from typing import Any, Callable, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from jobpipe.log import get_logger

log = get_logger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    """The call failed or its output never validated. `last` holds the last schema-valid output, if any."""

    def __init__(self, message: str, last: object = None) -> None:
        super().__init__(message)
        self.last = last


class LLMAuthError(LLMError):
    """The seat login is missing or expired. Every later call would fail too, so the run stops."""


@dataclass
class LLMUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0  # API-equivalent estimate reported by the CLI; the seat is not billed per token
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add(self, input_tokens: int, output_tokens: int, cost: float) -> None:
        with self.lock:
            self.calls += 1
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cost_usd += cost


@dataclass
class RawResult:
    data: dict
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


class Backend(Protocol):
    name: str

    def complete(self, *, system: str, prompt: str, schema: dict, model: str, effort: str, task: str) -> RawResult: ...


def load_prompt(name: str) -> str:
    return resources.files("jobpipe.prompts").joinpath(f"{name}.md").read_text(encoding="utf-8")


def untrusted(tag: str, text: str) -> str:
    """Wrap untrusted text so the model treats it as data. Closing tags inside the text are neutralised."""
    safe = text.replace(f"</{tag}>", f"</ {tag}>")
    return f"<{tag}>\n{safe}\n</{tag}>"


def strict_schema(model: type[BaseModel]) -> dict:
    """pydantic JSON schema, inlined, for the CLI's --json-schema."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return inline(defs[node["$ref"].split("/")[-1]])
            return {k: inline(v) for k, v in node.items() if k not in ("title",)}
        if isinstance(node, list):
            return [inline(x) for x in node]
        return node

    return inline(schema)


class LLMGateway:
    def __init__(self, backend: Backend, usage: LLMUsage | None = None) -> None:
        self.backend = backend
        self.usage = usage or LLMUsage()

    def call(
        self,
        *,
        task: str,
        system: str,
        prompt: str,
        output: type[T],
        model: str,
        effort: str = "low",
        retries: int = 1,
        validate: Callable[[T], list[str]] | None = None,
    ) -> T:
        """Run one call. On schema or `validate` failure, retry with the problems fed back."""
        schema = strict_schema(output)
        problems: list[str] = []
        last: T | None = None
        for attempt in range(retries + 1):
            full_prompt = prompt
            if problems:
                full_prompt += "\n\nYour previous answer was rejected for these reasons. Fix every one:\n- " + "\n- ".join(problems)
            raw = self.backend.complete(system=system, prompt=full_prompt, schema=schema, model=model, effort=effort, task=task)
            self.usage.add(raw.input_tokens, raw.output_tokens, raw.cost_usd)
            try:
                result = output.model_validate(raw.data)
            except ValidationError as e:
                problems = [f"{'.'.join(map(str, err['loc']))}: {err['msg']}" for err in e.errors()][:12]
                log.info("%s: output failed schema (attempt %d): %s", task, attempt + 1, problems[:3])
                continue
            last = result
            problems = validate(result) if validate else []
            if not problems:
                return result
            log.info("%s: output failed checks (attempt %d): %s", task, attempt + 1, problems[:3])
        raise LLMError(f"{task}: no valid output after {retries + 1} attempts: {problems[:5]}", last=last)


def make_backend(cfg: Any, mock_handlers: dict[str, Callable[[str], dict]] | None = None) -> Backend:
    from jobpipe.llm.claude_code import ClaudeCodeBackend
    from jobpipe.llm.mock import MockBackend

    if cfg.llm.backend == "mock":
        return MockBackend(mock_handlers or {})
    return ClaudeCodeBackend(cfg.llm)


def dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)

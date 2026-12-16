"""Backend that runs Claude on an Enterprise seat through the Claude Code CLI (`claude -p`).

Locked down on every call:
- `--tools ""` (the only tool left is the CLI's StructuredOutput, which `--json-schema` adds),
- `--strict-mcp-config` with no MCP servers, `--restricted` (no user/project settings or hooks),
- `--no-session-persistence`, run from a fresh empty temp directory,
- `ANTHROPIC_API_KEY` removed from the environment so it can never bill an API key.
The init event is checked: if any other tool or MCP server is present, the call is refused.

Auth: locally the logged-in CLI; in CI the `CLAUDE_CODE_OAUTH_TOKEN` secret (from `claude setup-token`).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from typing import Callable

from jobpipe.config import LLMConfig
from jobpipe.llm.gateway import LLMAuthError, LLMError, RawResult
from jobpipe.log import get_logger

log = get_logger(__name__)
# Never handed to claude -p: API keys (seat only) and every pipeline secret except the seat token itself.
STRIPPED_ENV = frozenset({"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                          "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN",
                          "JSEARCH_API_KEY", "NTFY_TOPIC"})

ALLOWED_TOOLS = {"StructuredOutput"}
Runner = Callable[[list[str], str, dict, str, int], subprocess.CompletedProcess]


def _run(cmd: list[str], stdin: str, env: dict, cwd: str, timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=stdin, capture_output=True, text=True, env=env, cwd=cwd, timeout=timeout)


class ClaudeCodeBackend:
    name = "claude_code"

    def __init__(self, cfg: LLMConfig, runner: Runner = _run) -> None:
        self.cfg = cfg
        self.runner = runner

    def build_command(self, *, system: str, schema: dict, model: str, effort: str) -> list[str]:
        return [
            self.cfg.claude_bin, "-p",
            "--restricted",
            "--tools", "",
            "--strict-mcp-config",
            "--no-session-persistence",
            "--model", model,
            "--effort", effort,
            "--output-format", "stream-json",
            "--verbose",
            "--system-prompt", system,
            "--json-schema", json.dumps(schema, separators=(",", ":")),
        ]

    @staticmethod
    def child_env() -> dict:
        env = {k: v for k, v in os.environ.items() if k not in STRIPPED_ENV}
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        return env

    def complete(self, *, system: str, prompt: str, schema: dict, model: str, effort: str, task: str) -> RawResult:
        cmd = self.build_command(system=system, schema=schema, model=model, effort=effort)
        with tempfile.TemporaryDirectory(prefix="jobpipe-llm-") as cwd:
            try:
                proc = self.runner(cmd, prompt, self.child_env(), cwd, self.cfg.timeout_seconds)
            except subprocess.TimeoutExpired as e:
                raise LLMError(f"{task}: claude -p timed out after {self.cfg.timeout_seconds}s") from e
            except FileNotFoundError as e:
                raise LLMError(f"{task}: '{self.cfg.claude_bin}' not found; install Claude Code") from e
        return parse_stream(proc.stdout, proc.returncode, proc.stderr, task)


AUTH_FAILURE = re.compile(r"failed to authenticate|not logged in|oauth (session|token) (has )?expired|invalid api key|/login", re.I)
AUTH_FIX = "the Claude CLI login expired: locally run `claude auth login`; in CI refresh CLAUDE_CODE_OAUTH_TOKEN (`claude setup-token`)"


def _raise_if_auth(task: str, text: str) -> None:
    if AUTH_FAILURE.search(text or ""):
        raise LLMAuthError(f"{task}: {AUTH_FIX} ({text.strip()[:120]})")


def parse_stream(stdout: str, returncode: int, stderr: str, task: str) -> RawResult:
    init = None
    result = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            init = event
        elif event.get("type") == "result":
            result = event
    if init is None:
        tail = (stderr or stdout)[-300:]
        _raise_if_auth(task, tail)
        raise LLMError(f"{task}: claude -p produced no init event (exit {returncode}): {tail}")
    tools = set(init.get("tools") or [])
    if tools - ALLOWED_TOOLS or init.get("mcp_servers"):
        raise LLMError(f"{task}: refusing output, session had tools {sorted(tools)} / MCP {init.get('mcp_servers')}")
    if result is None:
        raise LLMError(f"{task}: claude -p returned no result (exit {returncode})")
    if result.get("is_error"):
        _raise_if_auth(task, str(result.get("result")))
        raise LLMError(f"{task}: claude -p error: {str(result.get('result'))[:300]}")
    data = result.get("structured_output")
    if data is None:
        try:
            data = json.loads(result.get("result") or "")
        except json.JSONDecodeError as e:
            raise LLMError(f"{task}: no structured output") from e
    usage = result.get("usage") or {}
    in_tokens = int(usage.get("input_tokens", 0)) + int(usage.get("cache_read_input_tokens", 0)) + int(
        usage.get("cache_creation_input_tokens", 0))
    return RawResult(data=data, input_tokens=in_tokens, output_tokens=int(usage.get("output_tokens", 0)),
                     cost_usd=float(result.get("total_cost_usd") or 0.0))

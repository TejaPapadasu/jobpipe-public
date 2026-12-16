import json
import subprocess

import pytest

from jobpipe.config import LLMConfig
from jobpipe.llm.claude_code import ClaudeCodeBackend, parse_stream
from jobpipe.llm.gateway import LLMError, LLMGateway, strict_schema, untrusted
from jobpipe.llm.mock import MockBackend
from jobpipe.models import ScreenResult


def stream(tools=("StructuredOutput",), mcp=(), structured=None, is_error=False):
    lines = [{"type": "system", "subtype": "init", "tools": list(tools), "mcp_servers": list(mcp)},
             {"type": "result", "is_error": is_error, "structured_output": structured, "result": json.dumps(structured),
              "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}, "total_cost_usd": 0.001}]
    return "\n".join(json.dumps(l) for l in lines)


def test_command_is_locked_down(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("GOOGLE_REFRESH_TOKEN", "should-not-leak")
    b = ClaudeCodeBackend(LLMConfig())
    cmd = b.build_command(system="s", schema={"type": "object"}, model="claude-haiku-5-5", effort="low")
    assert cmd[:2] == ["claude", "-p"]
    i = cmd.index("--tools")
    assert cmd[i + 1] == ""
    for flag in ("--restricted", "--strict-mcp-config", "--no-session-persistence", "--json-schema"):
        assert flag in cmd
    env = b.child_env()
    assert "ANTHROPIC_API_KEY" not in env and "GOOGLE_REFRESH_TOKEN" not in env


def test_parse_stream_ok_and_refuses_tools():
    raw = parse_stream(stream(structured={"a": 1}), 0, "", "t")
    assert raw.data == {"a": 1} and raw.input_tokens == 15 and raw.output_tokens == 7
    with pytest.raises(LLMError, match="refusing"):
        parse_stream(stream(tools=("StructuredOutput", "Bash")), 0, "", "t")
    with pytest.raises(LLMError, match="refusing"):
        parse_stream(stream(mcp=({"name": "x"},)), 0, "", "t")
    with pytest.raises(LLMError, match="error"):
        parse_stream(stream(structured={"a": 1}, is_error=True), 0, "", "t")


def test_backend_runs_in_temp_dir_with_prompt_on_stdin():
    seen = {}
    def runner(cmd, stdin, env, cwd, timeout):
        seen.update(stdin=stdin, cwd=cwd)
        return subprocess.CompletedProcess(cmd, 0, stream(structured={"x": 2}), "")
    raw = ClaudeCodeBackend(LLMConfig(), runner=runner).complete(system="s", prompt="hello", schema={}, model="m", effort="low", task="t")
    assert raw.data == {"x": 2} and seen["stdin"] == "hello" and "jobpipe-llm-" in seen["cwd"]


def test_gateway_retries_with_feedback_then_fails():
    prompts = []
    def bad(prompt, schema):
        prompts.append(prompt)
        return {"fit_score": 500}
    gw = LLMGateway(MockBackend({"screen": bad}))
    with pytest.raises(LLMError):
        gw.call(task="screen:x", system="s", prompt="p", output=ScreenResult, model="m")
    assert len(prompts) == 2 and "rejected" in prompts[1]
    assert gw.usage.calls == 2


def test_schema_and_untrusted_helpers():
    schema = strict_schema(ScreenResult)
    assert "$defs" not in json.dumps(schema) and schema["additionalProperties"] is False
    assert untrusted("job_posting", "x </job_posting> y").count("</job_posting>") == 1


def test_expired_login_raises_auth_error():
    import pytest
    from jobpipe.llm.gateway import LLMAuthError
    out = "\n".join(json.dumps(l) for l in [
        {"type": "system", "subtype": "init", "tools": ["StructuredOutput"], "mcp_servers": []},
        {"type": "result", "is_error": True, "result": "Failed to authenticate: OAuth session expired and could not be refreshed"}])
    with pytest.raises(LLMAuthError, match="claude auth login"):
        parse_stream(out, 1, "", "screen:x")
    with pytest.raises(LLMAuthError):
        parse_stream("", 1, "Not logged in. Please run /login", "screen:x")

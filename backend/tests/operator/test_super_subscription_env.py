"""The super-operator's session runs under the owner's subscription, whatever the backend's environment holds."""

import inspect

from app.operator.agents import server_proc
from app.superop import service


def test_no_api_key_token_provider_switch_or_endpoint_passes(monkeypatch):
    gone = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
            "ANTHROPIC_BASE_URL", "CLAUDE_X_BASE_URL", "HARNESS_DATA_DIR", "DISPLAY")
    kept = ("CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CONFIG_DIR", "OPENAI_API_KEY", "OTHER_BASE_URL")
    for name in (*gone, *kept):
        monkeypatch.setenv(name, "x")
    env = server_proc.subscription_env("HARNESS_")
    assert not [n for n in gone if n in env]
    assert all(n in env for n in kept) and "PATH" in env


def test_the_super_operator_is_launched_with_that_environment():
    source = inspect.getsource(service.SuperService.start)
    assert 'server_proc.subscription_env("HARNESS_")' in source and "agent_env(" not in source


def test_the_operators_environment_is_unchanged(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert "ANTHROPIC_API_KEY" in server_proc.agent_env("HARNESS_")

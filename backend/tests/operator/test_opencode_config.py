import json
from pathlib import Path

import pytest

from app.operator.agents.opencode_config import ProviderKeyError, config
from app.providers.catalog import Catalog

REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def cat():
    return Catalog(REPO / "config" / "models.yaml")


def test_permissions_edit_mode(cat, tmp_path):
    c = config("edit", "openai/gpt-5.4-mini", cat, {"HARNESS_SLUG": "wf"}, Path("/py"), tmp_path / "tok", tmp_path / "tix",
               tmp_path / "p.md", tmp_path / "skills")
    rules = c["permissions"]
    assert rules[0] == {"action": "*", "resource": "*", "effect": "allow"}
    assert all(r["effect"] != "ask" for r in rules)
    for res in ("workflows/**", "data/**", "config/**", ".env"):
        assert {"action": "edit", "resource": res, "effect": "deny"} in rules
    tok = str((tmp_path / "tok").resolve())
    tix = str((tmp_path / "tix").resolve())
    for d in (tok, tix):
        assert {"action": "read", "resource": f"{d}/**", "effect": "deny"} in rules
        assert {"action": "edit", "resource": f"{d}/**", "effect": "deny"} in rules
    assert {"action": "shell", "resource": "*", "effect": "deny"} not in rules
    assert c["model"] == "openai/gpt-5.4-mini"
    assert c["instructions"] == [str(tmp_path / "p.md")]
    assert c["skills"] == [str(tmp_path / "skills")]


def test_permissions_monitor_denies_shell(cat, tmp_path):
    c = config("monitor", "", cat, {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    assert {"action": "shell", "resource": "*", "effect": "deny"} in c["permissions"]
    assert "model" not in c


def test_harness_server_entry(cat, tmp_path):
    c = config("edit", "", cat, {"HARNESS_SLUG": "wf"}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    h = c["mcp"]["servers"]["harness"]
    assert h["type"] == "local"
    assert h["command"] == ["/py", "-P", "-m", "app.operator.mcp_server"]
    assert h["environment"]["HARNESS_AGENT"] == "opencode" and h["environment"]["HARNESS_SLUG"] == "wf"
    assert h["environment"]["PYTHONPATH"]


def test_deepinfra_becomes_custom_provider(cat, tmp_path):
    c = config("edit", "deepinfra/meta-llama/x", cat, {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    p = c["providers"]["deepinfra"]
    assert p["package"] == "@opencode/ai/providers/openai-compatible"
    assert p["settings"]["baseURL"] == "https://api.deepinfra.com/v1/openai" and p["env"] == ["DEEPINFRA_API_KEY"]
    assert list(c["providers"]) == ["deepinfra"]  # only the chosen model's provider


def test_only_the_chosen_providers_entry_is_written(tmp_path):
    yml = tmp_path / "models.yaml"
    yml.write_text(
        "providers:\n"
        "  openai: {kind: openai_compat, base_url: https://api.openai.com/v1, api_key_env: OPENAI_API_KEY}\n"
        "  local: {kind: openai_compat, base_url: http://localhost:8001/v1}\n"
        "  broken: {kind: openai_compat}\n"  # no base_url: baseURL null would break every Start
    )
    cat = Catalog(yml)
    args = ({}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    # built in: only the model is declared; OpenCode keeps its own URL and key variable
    assert config("edit", "openai/gpt-5.4-mini", cat, *args)["providers"] == {"openai": {"models": {"gpt-5.4-mini": {}}}}
    assert "providers" not in config("edit", "", cat, *args)
    c = config("edit", "local/qwen", cat, *args)
    assert c["providers"] == {"local": {"package": "@opencode/ai/providers/openai-compatible",
                                        "settings": {"baseURL": "http://localhost:8001/v1"}, "env": [],
                                        "models": {"qwen": {}}}}
    assert "null" not in json.dumps(c)


def test_config_never_contains_the_key(cat, tmp_path):
    c = config("edit", "openai/gpt-5.4-mini", cat, {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    assert "sk-" not in json.dumps(c)


def test_a_chosen_provider_without_base_url_is_refused(tmp_path):
    yml = tmp_path / "models.yaml"
    yml.write_text("providers:\n  broken: {kind: openai_compat}\n")
    with pytest.raises(ProviderKeyError, match="broken has no base_url in config/models.yaml"):
        config("edit", "broken/x", Catalog(yml), {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)


def test_opencode_may_use_only_the_chosen_model(cat, tmp_path):
    # OpenCode 2.3.0, checked offline: without these it swaps an unknown id for another model of the
    # provider, makes side calls on its own small model, and with no usable provider falls back to
    # its free online model.
    args = ({}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    for model, provider, model_id in (("openai/gpt-5.4-mini", "openai", "gpt-5.4-mini"),
                                      ("anthropic/claude-opus-5-5", "anthropic", "claude-opus-5-5"),
                                      ("deepinfra/meta-llama/x", "deepinfra", "meta-llama/x")):
        c = config("edit", model, cat, *args)
        assert c["model"] == model and c["small_model"] == model
        assert c["enabled_providers"] == [provider]
        assert c["providers"][provider]["models"] == {model_id: {}}
    c = config("edit", "", cat, *args)
    assert "small_model" not in c and "enabled_providers" not in c


def test_config_points_provider_at_proxy(cat, tmp_path):
    args = ({}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    proxy = {"proxy_url": "http://127.0.0.1:7777", "proxy_token": "tok-1"}
    # built in providers get an entry now: models, the proxy as base, the token as key, no env
    for model, provider, model_id in (("openai/gpt-5.4-mini", "openai", "gpt-5.4-mini"),
                                      ("anthropic/claude-opus-5-5", "anthropic", "claude-opus-5-5"),
                                      ("openrouter/x/y", "openrouter", "x/y")):
        p = config("edit", model, cat, *args, **proxy)["providers"][provider]
        assert p == {"settings": {"baseURL": f"http://127.0.0.1:7777/p/{provider}", "apiKey": "tok-1"},
                     "env": [], "models": {model_id: {}}}
    c = config("edit", "deepinfra/zai-org/GLM-4.6", cat, *args, **proxy)
    assert c["providers"]["deepinfra"] == {
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": "http://127.0.0.1:7777/p/deepinfra", "apiKey": "tok-1"},
        "env": [], "models": {"zai-org/GLM-4.6": {}}}
    assert list(c["providers"]) == ["deepinfra"]
    assert "https://api.deepinfra.com" not in json.dumps(c)
    # without a token (a local provider) the entry is as before
    assert "apiKey" not in json.dumps(config("edit", "local/qwen", cat, *args))

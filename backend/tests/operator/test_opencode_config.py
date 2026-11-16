import json
from pathlib import Path

import pytest

from app.operator.agents.opencode_config import ProviderKeyError, config, provider_key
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
    assert "providers" not in config("edit", "openai/gpt-5.4-mini", cat, *args)  # built in: no entry
    assert "providers" not in config("edit", "", cat, *args)
    c = config("edit", "local/qwen", cat, *args)
    assert c["providers"] == {"local": {"package": "@opencode/ai/providers/openai-compatible",
                                        "settings": {"baseURL": "http://localhost:8001/v1"}, "env": []}}
    assert "null" not in json.dumps(c)


def test_provider_key(cat, tmp_path):
    env = tmp_path / ".env"; env.write_text("OPENAI_API_KEY=sk-test\nTOGETHER_API_KEY=\n")
    assert provider_key("openai/gpt-5.4-mini", cat, env) == ("OPENAI_API_KEY", "sk-test")
    assert provider_key("local/qwen", cat, env) is None
    assert provider_key("", cat, env) is None
    with pytest.raises(ProviderKeyError, match="set DEEPINFRA_API_KEY in .env"):
        provider_key("deepinfra/x", cat, env)
    with pytest.raises(ProviderKeyError, match="set TOGETHER_API_KEY in .env"):
        provider_key("together/x", cat, env)
    with pytest.raises(ProviderKeyError, match="set OPENAI_API_KEY in .env"):
        provider_key("openai/x", cat, tmp_path / "missing.env")
    with pytest.raises(ProviderKeyError, match="nope is not in config/models.yaml"):
        provider_key("nope/x", cat, env)


def test_config_never_contains_the_key(cat, tmp_path):
    c = config("edit", "openai/gpt-5.4-mini", cat, {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)
    assert "sk-" not in json.dumps(c)


def test_a_chosen_provider_without_base_url_is_refused(tmp_path):
    yml = tmp_path / "models.yaml"
    yml.write_text("providers:\n  broken: {kind: openai_compat}\n")
    with pytest.raises(ProviderKeyError, match="broken has no base_url in config/models.yaml"):
        config("edit", "broken/x", Catalog(yml), {}, Path("/py"), tmp_path, tmp_path, tmp_path / "p.md", tmp_path)

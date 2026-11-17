"""The JSON config an OpenCode Operator starts with (OPENCODE_CONFIG_CONTENT), and its provider key.

The key itself never goes in the config: OpenCode reads it from the environment variable
the provider entry names."""

from pathlib import Path

from dotenv import dotenv_values

from app.operator import files
from app.providers.catalog import Catalog

OPENCODE_BUILTIN_PROVIDERS = ("openai", "anthropic", "openrouter")
_OPENAI_COMPATIBLE = "@opencode/ai/providers/openai-compatible"


class ProviderKeyError(Exception):
    """The message is the text shown to the owner."""


def provider_key(model: str, catalog: Catalog, env_file: Path) -> tuple[str, str] | None:
    if not model:
        return None
    provider = model.split("/", 1)[0]
    cfg = catalog.providers.get(provider)
    if cfg is None:
        raise ProviderKeyError(f"{provider} is not in config/models.yaml")
    if not cfg.api_key_env:
        return None
    value = (dotenv_values(env_file).get(cfg.api_key_env) if env_file.is_file() else None) or ""
    if not value.strip():
        raise ProviderKeyError(f"set {cfg.api_key_env} in .env")
    return cfg.api_key_env, value


def _permissions(mode: str, tokens_dir: Path, tickets_dir: Path) -> list[dict[str, str]]:
    # The same denies as files.write_settings gives Claude Code. No rule asks: nothing
    # may stop to wait for an answer.
    def deny(action: str, resource: str) -> dict[str, str]:
        return {"action": action, "resource": resource, "effect": "deny"}

    rules = [{"action": "*", "resource": "*", "effect": "allow"}]
    rules += [deny("edit", res) for res in ("workflows/**", "data/**", "config/**", ".env")]
    for d in (tokens_dir.resolve(), tickets_dir.resolve()):
        rules += [deny("read", f"{d}/**"), deny("edit", f"{d}/**")]
    if mode == "monitor":
        rules.append(deny("shell", "*"))
    return rules


def config(mode: str, model: str, catalog: Catalog, harness_env: dict[str, str], python: Path,
           tokens_dir: Path, tickets_dir: Path, prompt_file: Path, skills_dir: Path) -> dict:
    data: dict = {}
    name, _, model_id = model.partition("/") if model else ("", "", "")
    if model:
        # OpenCode 2.3.0 otherwise drifts off the chosen model without saying so (checked offline):
        # it swaps an id it does not know for another of the provider's models, makes title and
        # summary calls on its own small model, and with no usable provider uses its free online one.
        data["model"] = model
        data["small_model"] = model
        data["enabled_providers"] = [name]
    data["mcp"] = {"servers": {files.SERVER_NAME: {
        "type": "local",
        "command": [str(python), "-P", "-m", "app.operator.mcp_server"],
        "environment": {**harness_env, "HARNESS_AGENT": "opencode", "PYTHONPATH": str(files.BACKEND)},
    }}}
    data["permissions"] = _permissions(mode, tokens_dir, tickets_dir)
    data["instructions"] = [str(prompt_file)]
    data["skills"] = [str(skills_dir)]
    # Only the chosen model's provider: another entry of models.yaml (one without a base_url, say)
    # never reaches this Start. A provider OpenCode knows keeps its own URL and key variable.
    p = catalog.providers.get(name)
    entry: dict = {}
    if p is not None and p.kind == "openai_compat" and name not in OPENCODE_BUILTIN_PROVIDERS:
        if not p.base_url:
            raise ProviderKeyError(f"{name} has no base_url in config/models.yaml")
        entry = {
            "package": _OPENAI_COMPATIBLE,
            "settings": {"baseURL": p.base_url},
            "env": [p.api_key_env] if p.api_key_env else [],
        }
    if model:
        data["providers"] = {name: {**entry, "models": {model_id: {}}}}
    return data

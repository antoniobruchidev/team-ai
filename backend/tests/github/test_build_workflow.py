"""Pins the security properties of the Actions fallback build workflow."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = ROOT / ".github" / "workflows"
BUILD = WORKFLOWS / "claude-build.yml"
SHA_RE = re.compile(r"anthropics/claude-code-action@([0-9a-f]{40})")


def _load() -> dict:
    return yaml.safe_load(BUILD.read_text())


def _steps() -> list[dict]:
    return _load()["jobs"]["build"]["steps"]


def _claude_steps() -> list[dict]:
    return [s for s in _steps() if "claude-code-action" in s.get("uses", "")]


def test_trigger_is_workflow_dispatch_only():
    data = _load()
    # PyYAML (YAML 1.1) parses the `on:` key as boolean True.
    trigger = data.get(True) or data.get("on")
    assert list(trigger) == ["workflow_dispatch"]
    inputs = trigger["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"branch", "plan", "auth", "commit"}
    assert inputs["commit"]["required"] is True and inputs["commit"]["type"] == "string"
    assert inputs["auth"]["type"] == "choice"
    assert inputs["auth"]["options"] == ["subscription", "api"]


def test_timeout_and_permissions():
    job = _load()["jobs"]["build"]
    assert job["timeout-minutes"] == 360
    assert job["permissions"] == {
        "contents": "write",
        "pull-requests": "write",
        "id-token": "write",
    }


def test_first_step_validates_inputs_through_env():
    first = _steps()[0]
    assert first["env"] == {
        "BRANCH": "${{ inputs.branch }}",
        "PLAN": "${{ inputs.plan }}",
        "COMMIT": "${{ inputs.commit }}",
    }
    assert "${{" not in first["run"]
    assert "^feat/[a-z0-9][a-z0-9-]{0,60}$" in first["run"]
    assert r"^docs/superpowers/plans/[A-Za-z0-9._-]+\.md$" in first["run"]
    assert "^[0-9a-f]{40}$" in first["run"]
    assert '"$COMMIT" =~' in first["run"]


def test_the_checkout_must_be_the_approved_commit():
    steps = _steps()
    checkout = next(i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/checkout"))
    check = steps[checkout + 1]
    assert check["env"] == {"COMMIT": "${{ inputs.commit }}"}
    assert "${{" not in check["run"]
    assert "git rev-parse HEAD" in check["run"] and '"$COMMIT"' in check["run"]
    assert "exit 1" in check["run"]


def test_no_input_interpolated_in_any_run_script():
    for step in _steps():
        assert "inputs." not in step.get("run", "")


def test_checkout_uses_the_branch_input():
    checkouts = [s for s in _steps() if s.get("uses", "").startswith("actions/checkout")]
    assert len(checkouts) == 1
    assert checkouts[0]["with"]["ref"] == "${{ inputs.branch }}"


def test_no_checkout_leaves_its_token_for_what_is_installed():
    for file in sorted(WORKFLOWS.glob("*.yml")):
        for job in yaml.safe_load(file.read_text())["jobs"].values():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("actions/checkout"):
                    assert step.get("with", {}).get("persist-credentials") is False, file.name


def test_action_pinned_to_the_same_sha_as_claude_yml():
    pinned = SHA_RE.search((WORKFLOWS / "claude.yml").read_text()).group(1)
    steps = _claude_steps()
    assert len(steps) == 2
    for step in steps:
        assert SHA_RE.search(step["uses"]).group(1) == pinned


def test_auth_split_between_the_two_steps():
    by_auth = {}
    for step in _claude_steps():
        assert "inputs.auth" in step["if"]
        key = "oauth" if "claude_code_oauth_token" in step["with"] else "api"
        by_auth[key] = step
    assert "'subscription'" in by_auth["oauth"]["if"]
    assert "'api'" in by_auth["api"]["if"]
    assert "ANTHROPIC_API_KEY" in by_auth["api"]["with"]["anthropic_api_key"]


def test_allowed_tools_are_narrow():
    for step in _claude_steps():
        args = step["with"]["claude_args"]
        m = re.search(r'--allowedTools "([^"]*)"', args)
        assert m, args
        tools = m.group(1).split(",")
        assert "Bash(git:*)" not in tools
        pushes = [t for t in tools if t.startswith("Bash(git push")]
        assert pushes == ["Bash(git push origin HEAD:${{ inputs.branch }})"]
        assert "feat/*" not in m.group(1)
        assert not any("claude/" in t or "main" in t for t in tools)
        for needed in ("Agent", "Read", "Edit", "Write", "Glob", "Grep"):
            assert needed in tools


def test_prompt_pins_branch_and_forbids_main_and_github_changes():
    for step in _claude_steps():
        prompt = step["with"]["prompt"]
        assert "${{ inputs.plan }}" in prompt
        assert "${{ inputs.commit }}" in prompt
        assert "git push origin HEAD:${{ inputs.branch }}" in prompt
        assert "never push to main" in prompt
        assert "do not change anything under .github/" in prompt


def test_github_dir_is_disallowed_for_edits():
    for step in _claude_steps():
        assert (
            '--disallowedTools "Edit(.github/**),Write(.github/**)"'
            in step["with"]["claude_args"]
        )


def test_one_build_per_branch_at_a_time():
    job = _load()["jobs"]["build"]
    assert job["concurrency"] == {
        "group": "claude-build-${{ inputs.branch }}",
        "cancel-in-progress": False,
    }

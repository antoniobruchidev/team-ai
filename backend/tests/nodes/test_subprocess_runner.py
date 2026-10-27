import pytest

from app.nodes.subprocess_runner import run_python


async def test_a_printed_secret_is_masked_in_logs_and_outputs():
    logs: list[str] = []
    out = await run_python(
        "print('token is', secrets['T'])\nresult = {'k': [secrets['T'], 'x'], 'n': 1}\nseen = config['a']",
        {}, ["result", "seen"], 10, on_log=logs.append, cancelled=lambda: False,
        extra={"config": {"a": 5}}, secrets={"T": "abc123secret"},
    )
    assert logs == ["token is ***"]
    assert out == {"result": {"k": ["***", "x"], "n": 1}, "seen": 5}


async def test_secrets_namespace_absent_when_not_given():
    out = await run_python(
        "result = 'secrets' in globals()", {}, ["result"], 10,
        on_log=lambda _l: None, cancelled=lambda: False,
    )
    assert out == {"result": False}


PEM = "-----BEGIN KEY-----\nMIIEvQIBADANBgkq\n-----END KEY-----"


async def test_multiline_secret_is_hidden_in_logs_and_result():
    logs: list[str] = []
    out = await run_python(
        "print(secrets['K'])\nresult = {secrets['K']: secrets['K'].splitlines()[1]}",
        {}, ["result"], 10, on_log=logs.append, cancelled=lambda: False, secrets={"K": PEM},
    )
    blob = "\n".join(logs) + repr(out)
    for part in ("BEGIN", "MIIE", "END KEY"):
        assert part not in blob
    assert len(logs) == 3


async def test_secret_is_masked_in_stderr():
    from app.nodes.base import NodeError

    with pytest.raises(NodeError) as e:
        await run_python(
            "raise RuntimeError(secrets['T'])", {}, ["result"], 10,
            on_log=lambda _l: None, cancelled=lambda: False, secrets={"T": "abc123secret"},
        )
    assert "abc123secret" not in str(e.value) and "***" in str(e.value)

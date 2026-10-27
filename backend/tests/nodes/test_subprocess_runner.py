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

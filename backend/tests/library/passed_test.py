"""A passing test record for a spec, so a test can propose that exact spec as a library node."""

from pydantic import ValidationError

from app.library.node_tests import spec_hash
from app.library.spec import LibrarySpec


async def passed_test(run_store, slug: str, spec) -> int:
    """Inserts a `passed` test of `spec` (a LibrarySpec or its dict) on workflow `slug`: every
    output of the spec expected present and found; returns the test id."""
    spec = spec if isinstance(spec, LibrarySpec) else LibrarySpec.model_validate(spec)
    names = [o.name for o in spec.outputs]
    expected = {n: {"present": True} for n in names}
    body = {"target": {"spec": spec.model_dump(mode="json")}, "inputs": {}, "expected": expected}
    id = await run_store.test_add(slug, body, spec_hash(spec), "running")
    await run_store.test_update(
        id, status="passed", outputs={n: "x" for n in names}, reached=[], log="", cost=0.0,
        checks=[{"output": n, "expected": {"present": True}, "actual": "x", "ok": True, "note": ""} for n in names],
    )
    return id


def passed_test_id(client, slug: str, spec) -> int:
    """`passed_test` from a sync test on the app `client` (a TestClient or an OperatorClient); 0, no
    test at all, for a spec that does not validate: such a proposal is refused for its spec first."""
    client = getattr(client, "_client", client)
    try:
        LibrarySpec.model_validate(spec)
    except ValidationError:
        return 0
    return client.portal.call(passed_test, client.app.state.run_store, slug, spec)

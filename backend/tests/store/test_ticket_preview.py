import pytest

from app.store.tickets import PREVIEW_URL, TicketError, TicketStateError, TicketStore

PR = "https://github.com/o/r/pull/7"
SHA = "a" * 40
NAME = "teamai-ticket-1-preview-x1y2"
URL = f"https://{NAME}-7441.app.github.dev"


async def plan_ticket(tmp_path, pr=PR):
    store = TicketStore(tmp_path)
    await store.file("flow", "Add a thing", "plan", "body", None)
    t = store.get(1)
    t["status"], t["branch"], t["pr"] = "building", "feat/add-a-thing", pr
    store._save(t)
    return store


def test_pattern_is_exact():
    assert PREVIEW_URL.match(URL) and PREVIEW_URL.match(URL + "/")


@pytest.mark.parametrize("url", [
    "https://other-name-7441.app.github.dev",
    f"http://{NAME}-7441.app.github.dev",
    f"https://{NAME}-7440.app.github.dev",
    f"https://{NAME}-7441.app.github.dev/login",
    f"https://{NAME}-7441.app.github.dev/?x=1",
    f"https://{NAME}-7441.app.github.dev.evil.com",
])
async def test_preview_url_must_match_recorded_name(tmp_path, url):
    store = await plan_ticket(tmp_path)
    await store.begin_preview(1)
    with pytest.raises(TicketError):
        await store.finish_preview(1, NAME, url, SHA, "backend: pass · web: pass")
    assert store.get(1)["preview_status"] == "starting"


async def test_finish_preview_records_fields(tmp_path):
    store = await plan_ticket(tmp_path)
    assert (await store.begin_preview(1))["preview_status"] == "starting"
    row = await store.finish_preview(1, NAME, URL, SHA, "backend: pass · web: fail")
    assert (row["preview_status"], row["preview_url"], row["preview_commit"], row["preview_tests"]) == (
        "ready", URL, SHA, "backend: pass · web: fail")
    assert "token" not in (tmp_path / "0001.md").read_text()


async def test_begin_preview_needs_open_pr(tmp_path):
    store = await plan_ticket(tmp_path, pr=None)
    with pytest.raises(TicketStateError):
        await store.begin_preview(1)
    store = await plan_ticket(tmp_path / "b")
    t = store.get(1)
    t["pr_closed_unmerged"] = True
    store._save(t)
    with pytest.raises(TicketStateError):
        await store.begin_preview(1)
    t["pr_closed_unmerged"], t["status"] = False, "merged"
    store._save(t)
    with pytest.raises(TicketStateError):
        await store.begin_preview(1)


async def test_second_preview_refused_while_running(tmp_path):
    store = await plan_ticket(tmp_path)
    await store.begin_preview(1)
    with pytest.raises(TicketStateError):
        await store.begin_preview(1)
    await store.finish_preview(1, NAME, URL, SHA, "t")
    with pytest.raises(TicketStateError):
        await store.begin_preview(1)
    await store.stop_preview(1)
    row = await store.begin_preview(1)
    assert row["preview_status"] == "starting" and row["preview_url"] is None and row["preview_tests"] is None


async def test_failed_is_one_line_cut_and_allows_retry(tmp_path):
    store = await plan_ticket(tmp_path)
    await store.begin_preview(1)
    row = await store.preview_failed(1, "boom\n" + "x" * 400)
    assert row["preview_status"] == "failed" and "\n" not in row["preview_tests"] and len(row["preview_tests"]) <= 300
    assert (await store.begin_preview(1))["preview_status"] == "starting"

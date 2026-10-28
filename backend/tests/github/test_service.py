import json
import logging
import stat

import httpx
import pytest

from app.config import Settings
from app.github.service import GitHubError, GitHubService

TOKEN = "ghp_SECRETTOKEN123"


def fake_git(url="https://github.com/acme/widgets.git\n", code=0):
    async def run(args):
        assert args == ["remote", "get-url", "origin"]
        return code, url
    return run


@pytest.fixture
def settings(tmp_path):
    return Settings(
        workflows_dir=tmp_path / "wf", data_dir=tmp_path / "data", env_file=tmp_path / ".env",
        tokens_dir=tmp_path / "tokens", tickets_dir=tmp_path / "tickets",
    )


def make(settings, handler, **kw):
    kw.setdefault("git", fake_git())
    return GitHubService(settings, transport=httpx.MockTransport(handler), **kw)


def ok_repo(request):
    return httpx.Response(200, json={"full_name": "acme/widgets"})


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/acme/widgets.git\n", ("acme", "widgets")),
    ("https://github.com/acme/widgets\n", ("acme", "widgets")),
    ("git@github.com:acme/widgets.git\n", ("acme", "widgets")),
    ("ssh://git@github.com/acme/widgets.git\n", ("acme", "widgets")),
])
async def test_repo_parses_github_remotes(settings, url, expected):
    assert await make(settings, ok_repo, git=fake_git(url)).repo() == expected


@pytest.mark.parametrize("url,code", [
    ("https://gitlab.com/acme/widgets.git\n", 0), ("git@example.com:acme/widgets.git\n", 0), ("", 2),
])
async def test_repo_refuses_non_github(settings, url, code):
    with pytest.raises(GitHubError):
        await make(settings, ok_repo, git=fake_git(url, code)).repo()


async def test_status_defaults(settings):
    s = await make(settings, ok_repo).status()
    assert s == {"configured": False, "repo": "acme/widgets", "default_auth": "subscription", "error": None, "exposed": True}


async def test_status_is_not_exposed_with_an_operator_os_user(settings):
    settings.operator_os_user = "harness-operator"
    assert (await make(settings, ok_repo).status())["exposed"] is False


async def test_status_without_a_github_origin(settings):
    s = await make(settings, ok_repo, git=fake_git("https://gitlab.com/a/b\n")).status()
    assert s["configured"] is False and s["repo"] is None and s["error"]


async def test_configure_probes_and_stores_the_token(settings):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={})

    svc = make(settings, handler)
    s = await svc.configure(TOKEN, "api")
    assert s == {"configured": True, "repo": "acme/widgets", "default_auth": "api", "error": None, "exposed": True}
    req = seen[0]
    assert req.method == "GET" and req.url.path == "/repos/acme/widgets"
    assert req.headers["authorization"] == f"Bearer {TOKEN}"
    assert req.headers["accept"] == "application/vnd.github+json"
    assert req.headers["x-github-api-version"] == "2022-11-28"
    f = settings.tokens_dir / "github_token"
    assert f.read_text() == TOKEN and stat.S_IMODE(f.stat().st_mode) == 0o600
    assert json.loads((settings.tokens_dir / "github.json").read_text()) == {"default_auth": "api"}
    assert TOKEN not in json.dumps(s)
    assert (await svc.status())["default_auth"] == "api"


async def test_refused_token_keeps_the_token_out_of_everything(settings, caplog):
    caplog.set_level(logging.DEBUG)
    svc = make(settings, lambda r: httpx.Response(401, json={"message": f"Bad credentials {TOKEN}"}))
    with pytest.raises(GitHubError) as e:
        await svc.configure(TOKEN, "subscription")
    assert str(e.value) == "GitHub refused the token: 401"
    assert TOKEN not in repr(e.value) and TOKEN not in caplog.text
    assert not (settings.tokens_dir / "github_token").exists()


async def test_unreachable_github_is_an_error_without_the_token(settings, caplog):
    def boom(request):
        raise httpx.ConnectError(f"cannot reach {request.headers['authorization']}")

    with pytest.raises(GitHubError) as e:
        await make(settings, boom).configure(TOKEN, "api")
    assert TOKEN not in str(e.value) and TOKEN not in caplog.text


async def test_set_default_auth_and_forget(settings):
    svc = make(settings, ok_repo)
    await svc.configure(TOKEN, "api")
    await svc.set_default_auth("subscription")
    assert (await svc.status())["default_auth"] == "subscription"
    await svc.forget()
    s = await svc.status()
    assert s["configured"] is False
    assert not (settings.tokens_dir / "github_token").exists()
    with pytest.raises(GitHubError):
        await svc.set_default_auth("bogus")


async def test_create_issue_sends_title_body_labels(settings):
    seen = []

    def handler(request):
        seen.append(request)
        if request.method == "POST":
            return httpx.Response(201, json={"html_url": "https://github.com/acme/widgets/issues/7", "labels": [{"name": "claude:api"}]})
        return httpx.Response(200, json={})

    svc = make(settings, handler)
    await svc.configure(TOKEN, "api")
    url = await svc.create_issue("A title", "A body", ["claude:api"])
    assert url == "https://github.com/acme/widgets/issues/7"
    post = seen[-1]
    assert post.url.path == "/repos/acme/widgets/issues"
    assert json.loads(post.content) == {"title": "A title", "body": "A body", "labels": ["claude:api"]}
    assert post.headers["authorization"] == f"Bearer {TOKEN}"


async def test_create_issue_failure_and_no_token(settings, caplog):
    svc = make(settings, lambda r: httpx.Response(422, json={"message": "nope"}))
    with pytest.raises(GitHubError):
        await svc.create_issue("t", "b", [])  # no token stored
    (settings.tokens_dir).mkdir(parents=True, exist_ok=True)
    (settings.tokens_dir / "github_token").write_text(TOKEN)
    with pytest.raises(GitHubError) as e:
        await svc.create_issue("t", "b", [])
    assert "422" in str(e.value) and TOKEN not in str(e.value) and TOKEN not in caplog.text


async def test_create_issue_refuses_a_dropped_label(settings):
    issue = "https://github.com/acme/widgets/issues/7"
    svc = stored(settings, lambda r: httpx.Response(201, json={"html_url": issue, "labels": []}))
    with pytest.raises(GitHubError) as e:
        await svc.create_issue("t", "b", ["claude:api"])
    assert str(e.value) == (
        "GitHub dropped the label claude:api: check the token can set labels and the label exists"
        f" (issue {issue} was created without it)"
    )


def stored(settings, handler):
    settings.tokens_dir.mkdir(parents=True, exist_ok=True)
    (settings.tokens_dir / "github_token").write_text(TOKEN)
    return make(settings, handler)


async def test_closing_pull_request_from_the_timeline(settings):
    pr = {"html_url": "https://github.com/acme/widgets/pull/9", "title": "Fix it", "head": {"ref": "claude/issue-7-x"}, "merged_at": "2026-10-28T10:00:00Z",
          "merge_commit_sha": "abcdef1234567"}

    def handler(request):
        if request.url.path == "/repos/acme/widgets/issues/7/timeline":
            return httpx.Response(200, json=[
                {"event": "labeled"},
                {"event": "cross-referenced", "source": {"issue": {"number": 9, "pull_request": {"url": "u"}}}},
                {"event": "closed", "commit_id": None},
            ])
        if request.url.path == "/repos/acme/widgets/pulls/9":
            return httpx.Response(200, json=pr)
        return httpx.Response(404)

    got = await stored(settings, handler).closing_pull_request(7)
    assert got == {"url": pr["html_url"], "title": "Fix it", "merged": True, "merge_commit": "abcdef1234567"}


async def test_closing_pull_request_open_pull_is_none(settings):
    def handler(request):
        if request.url.path.endswith("/timeline"):
            return httpx.Response(200, json=[
                {"event": "cross-referenced", "source": {"issue": {"number": 9, "pull_request": {}}}}])
        if request.url.path == "/repos/acme/widgets/pulls/9":
            return httpx.Response(200, json={"state": "open", "head": {"ref": "claude/issue-7-x"}, "html_url": "u", "title": "t", "merged_at": None,
                                             "merge_commit_sha": None})
        return httpx.Response(200, json=[])

    assert await stored(settings, handler).closing_pull_request(7) is None


async def test_closing_pull_request_branch_fallback(settings):
    def handler(request):
        if request.url.path.endswith("/timeline"):
            return httpx.Response(200, json=[{"event": "labeled"}])
        assert request.url.path == "/repos/acme/widgets/pulls"
        assert request.url.params["state"] == "closed"
        return httpx.Response(200, json=[
            {"head": {"ref": "claude/issue-70-other"}, "html_url": "x", "title": "no", "merged_at": None,
             "merge_commit_sha": None},
            {"head": {"ref": "claude/issue-7-abc"}, "html_url": "https://github.com/acme/widgets/pull/12",
             "title": "Closed unmerged", "merged_at": None, "merge_commit_sha": "deadbeef000"},
        ])

    got = await stored(settings, handler).closing_pull_request(7)
    assert got == {"url": "https://github.com/acme/widgets/pull/12", "title": "Closed unmerged",
                   "merged": False, "merge_commit": "deadbeef000"}


async def test_closing_pull_request_none_while_nothing_closed(settings):
    def handler(request):
        return httpx.Response(200, json=[])

    assert await stored(settings, handler).closing_pull_request(7) is None


BAD = "ghp_SECRET\u201dTOKEN"


@pytest.mark.parametrize("bad", [BAD, "ghp abc", "ghp\tabc", "   ", "ghp_\x00abc"])
async def test_invalid_token_characters_are_refused(settings, caplog, bad):
    caplog.set_level(logging.DEBUG)
    svc = make(settings, ok_repo)
    with pytest.raises(GitHubError) as e:
        await svc.configure(bad, "api")
    assert str(e.value) == "token has invalid characters"
    assert "SECRET" not in repr(e.value) and "SECRET" not in caplog.text
    assert not (settings.tokens_dir / "github_token").exists()


async def test_invalid_stored_token_is_refused_on_use(settings, caplog):
    settings.tokens_dir.mkdir(parents=True, exist_ok=True)
    (settings.tokens_dir / "github_token").write_text(BAD, encoding="utf-8")
    with pytest.raises(GitHubError) as e:
        await make(settings, ok_repo).create_issue("t", "b", [])
    assert str(e.value) == "token has invalid characters" and "SECRET" not in repr(e.value) + caplog.text


async def test_configure_strips_the_token(settings):
    await make(settings, ok_repo).configure(f" {TOKEN}\n", "api")
    assert (settings.tokens_dir / "github_token").read_text() == TOKEN


async def test_value_errors_from_httpx_are_reduced_to_the_type(settings, caplog):
    def boom(request):
        raise ValueError(f"bad {request.headers['authorization']}")

    with pytest.raises(GitHubError) as e:
        await make(settings, boom).configure(TOKEN, "api")
    assert TOKEN not in repr(e.value) + caplog.text and "ValueError" in str(e.value)


def pull(number, ref, body="", merged=True):
    return {"number": number, "html_url": f"https://github.com/acme/widgets/pull/{number}", "title": f"PR {number}",
            "state": "closed", "head": {"ref": ref}, "body": body,
            "merged_at": "2026-10-28T10:00:00Z" if merged else None, "merge_commit_sha": f"sha{number}0000"}


def xref(n):
    return {"event": "cross-referenced", "source": {"issue": {"number": n, "pull_request": {}}}}


async def test_unrelated_cross_referencing_pull_is_not_the_closer(settings):
    def handler(request):
        if request.url.path.endswith("/timeline"):
            return httpx.Response(200, json=[xref(9)])
        if request.url.path == "/repos/acme/widgets/pulls/9":
            return httpx.Response(200, json=pull(9, "feature/other", "see #7 for context"))
        return httpx.Response(200, json=[])

    assert await stored(settings, handler).closing_pull_request(7) is None


async def test_unrelated_cross_reference_falls_through_to_the_claude_branch(settings):
    def handler(request):
        if request.url.path.endswith("/timeline"):
            return httpx.Response(200, json=[xref(9)])
        if request.url.path == "/repos/acme/widgets/pulls/9":
            return httpx.Response(200, json=pull(9, "feature/other", "see #7"))
        return httpx.Response(200, json=[pull(12, "claude/issue-7-abc")])

    got = await stored(settings, handler).closing_pull_request(7)
    assert got["url"].endswith("/pull/12")


@pytest.mark.parametrize("body", ["Closes #7", "fixes #7.", "This RESOLVES #7"])
async def test_timeline_pull_that_closes_the_issue_by_keyword(settings, body):
    def handler(request):
        if request.url.path.endswith("/timeline"):
            return httpx.Response(200, json=[xref(9)])
        return httpx.Response(200, json=pull(9, "feature/x", body))

    got = await stored(settings, handler).closing_pull_request(7)
    assert got["url"].endswith("/pull/9")


async def test_keyword_for_another_issue_does_not_match(settings):
    def handler(request):
        if request.url.path.endswith("/timeline"):
            return httpx.Response(200, json=[xref(9)])
        if request.url.path == "/repos/acme/widgets/pulls/9":
            return httpx.Response(200, json=pull(9, "feature/x", "Closes #70"))
        return httpx.Response(200, json=[])

    assert await stored(settings, handler).closing_pull_request(7) is None

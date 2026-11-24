def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json() == {"ok": True}


def test_spa_fallback_serves_index_when_dist_present(tmp_path):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>APP</html>")
    (dist / "assets" / "a.js").write_text("console.log(1)")
    (dist / "favicon.svg").write_text("<svg/>")
    s = Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "d",
                 env_file=tmp_path / ".env", tokens_dir=tmp_path / "tokens", frontend_dist=dist)
    with TestClient(create_app(s)) as c:
        assert "APP" in c.get("/").text
        assert "APP" in c.get("/some/route").text
        assert c.get("/assets/a.js").text == "console.log(1)"
        assert c.get("/favicon.svg").text == "<svg/>"
        assert c.get("/api/nope").status_code == 404
        assert c.get("/api/nope").headers["content-type"].startswith("application/json")
        assert c.get("/healthz").json() == {"ok": True}
        assert "../" not in c.get("/..%2f..%2fetc/passwd").text
        # A frame's own navigations stay off the network: a Display page cannot load a remote one.
        for path in ("/", "/some/route", "/index.html"):
            assert c.get(path).headers["content-security-policy"] == "frame-src 'self' blob: data:"


def test_no_spa_when_dist_missing(tmp_path):
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    s = Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "d",
                 env_file=tmp_path / ".env", tokens_dir=tmp_path / "tokens", frontend_dist=tmp_path / "none")
    with TestClient(create_app(s)) as c:
        assert c.get("/").status_code == 404

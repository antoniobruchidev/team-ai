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


def test_spa_serves_gesture_assets_same_origin_and_its_csp_lets_them_run(tmp_path):
    """Hand gestures load MediaPipe's WASM and model from /assets/gestures/; the SPA's CSP must not
    name any external origin, and must not block WASM, workers or the camera."""
    import re

    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import SPA_CSP, create_app

    dist = tmp_path / "dist"
    (dist / "assets" / "gestures" / "wasm").mkdir(parents=True)
    (dist / "index.html").write_text("<html>APP</html>")
    (dist / "assets" / "gestures" / "wasm" / "vision_wasm_internal.wasm").write_bytes(b"\0asm")
    (dist / "assets" / "gestures" / "wasm" / "vision_wasm_internal.js").write_text("var x")
    (dist / "assets" / "gestures" / "hand_landmarker.task").write_bytes(b"PK")
    s = Settings(workflows_dir=tmp_path / "wf", data_dir=tmp_path / "d",
                 env_file=tmp_path / ".env", tokens_dir=tmp_path / "tokens", frontend_dist=dist)
    with TestClient(create_app(s)) as c:
        wasm = c.get("/assets/gestures/wasm/vision_wasm_internal.wasm")
        assert wasm.status_code == 200 and wasm.headers["content-type"] == "application/wasm"
        assert c.get("/assets/gestures/wasm/vision_wasm_internal.js").status_code == 200
        assert c.get("/assets/gestures/hand_landmarker.task").content == b"PK"
        page = c.get("/")
        csp = page.headers["content-security-policy"]
        assert "permissions-policy" not in page.headers  # nothing blocks the camera
    assert csp == SPA_CSP
    assert not re.search(r"https?:|wss?:|//|\*", csp), csp  # no external origin, no wildcard
    directives = {d.split()[0] for d in csp.split(";") if d.strip()}
    # script-src / default-src / worker-src would need 'wasm-unsafe-eval' and a worker source
    assert not directives & {"default-src", "script-src", "worker-src", "child-src", "connect-src"}, directives

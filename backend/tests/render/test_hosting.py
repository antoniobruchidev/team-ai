import hashlib
import os

import httpx
import pytest
import respx

from app.nolinks import Folder
from app.render import hosting


def _host(file, hosted, base):
    return hosting.host(Folder(file.parent), file.name, Folder(hosted), base)


def _hosted_name(file):
    return hashlib.sha256(file.read_bytes()).hexdigest() + file.suffix.lower()


def _old(p, age_s, now):
    os.utime(p, (now - age_s, now - age_s), follow_symlinks=False)


def test_same_bytes_same_name_no_second_copy(tmp_path):
    a, b = tmp_path / "a.PNG", tmp_path / "b.png"
    a.write_bytes(b"xyz")
    b.write_bytes(b"xyz")
    hosted = tmp_path / "h"
    hosted.mkdir()
    u1 = _host(a, hosted, "https://x.test/pub/")
    u2 = _host(b, hosted, "https://x.test/pub")
    assert u1 == u2 == "https://x.test/pub/" + _hosted_name(a)
    assert _hosted_name(a).endswith(".png")
    assert len(list(hosted.iterdir())) == 1


def test_host_touches_mtime_when_present(tmp_path):
    a = tmp_path / "a.png"
    a.write_bytes(b"xyz")
    hosted = tmp_path / "h"
    hosted.mkdir()
    _host(a, hosted, "https://x.test")
    dest = hosted / _hosted_name(a)
    os.utime(dest, (1, 1))
    _host(a, hosted, "https://x.test")
    assert dest.stat().st_mtime > 1000


def test_refuses_other_types(tmp_path):
    t = tmp_path / "a.txt"
    t.write_text("x")
    with pytest.raises(ValueError):
        _host(t, tmp_path, "https://x.test")


def test_host_refuses_symlink_and_non_file_sources(tmp_path):
    real = tmp_path / "real.png"
    real.write_bytes(b"x")
    link = tmp_path / "link.png"
    link.symlink_to(real)
    d = tmp_path / "dir.png"
    d.mkdir()
    hosted = tmp_path / "h"
    hosted.mkdir()
    for bad in (link, d, tmp_path / "missing.png"):
        with pytest.raises(ValueError):
            _host(bad, hosted, "https://x.test")
    assert list(hosted.iterdir()) == []


def test_sweep_deletes_only_old_hosted_files(tmp_path):
    now = 10_000_000.0
    o, f, mine = "a" * 64 + ".png", "b" * 64 + ".mp4", "c" * 64 + ".jpg"
    old, fresh, txt = tmp_path / o, tmp_path / f, tmp_path / "t.txt"
    other = tmp_path / "keep-me.png"  # an old hosted-type file not named by its hash: never swept
    upper = tmp_path / ("E" * 64 + ".png")  # not "A": a Mac's disk takes that for `old`
    for p in (old, fresh, txt, other, upper):
        p.write_bytes(b"x")
    _old(old, 25 * 3600, now)
    _old(fresh, 3600, now)
    _old(txt, 25 * 3600, now)
    _old(other, 25 * 3600, now)
    _old(upper, 25 * 3600, now)
    target = tmp_path / "target.png"
    target.write_bytes(b"x")
    _old(target, 25 * 3600, now)
    # keep target out of the swept dir: link lives in swept dir, target elsewhere
    swept = tmp_path / "s"
    swept.mkdir()
    for p in (old, fresh, txt, other, upper):
        p.rename(swept / p.name)
    link = swept / mine
    link.symlink_to(target)
    _old(link, 25 * 3600, now)
    sub = swept / ("d" * 64 + ".png")
    sub.mkdir()
    inner = sub / "i.png"
    inner.write_bytes(b"x")
    _old(inner, 25 * 3600, now)
    _old(sub, 25 * 3600, now)
    assert hosting.sweep(Folder(swept), now) == [o]
    assert sorted(p.name for p in swept.iterdir()) == sorted(
        ["E" * 64 + ".png", f, mine, "d" * 64 + ".png", "keep-me.png", "t.txt"])
    assert target.exists() and inner.exists()


def test_unhost_refuses_paths(tmp_path):
    hosted = tmp_path / "h"
    hosted.mkdir()
    outside = tmp_path / "x.png"
    outside.write_bytes(b"x")
    (hosted / "a.png").write_bytes(b"x")
    for bad in ["../x.png", "a/b.png", "..", "", "a.png\n", "a.txt", "/abs.png", "..\\x.png", ".png"]:
        assert hosting.unhost(Folder(hosted), bad) is False
    assert outside.exists() and (hosted / "a.png").exists()


def test_unhost_refuses_symlink_and_absent(tmp_path):
    hosted = tmp_path / "h"
    hosted.mkdir()
    target = tmp_path / "t.png"
    target.write_bytes(b"x")
    (hosted / "l.png").symlink_to(target)
    assert hosting.unhost(Folder(hosted), "l.png") is False
    assert target.exists()
    assert hosting.unhost(Folder(hosted), "nope.png") is False


def test_unhost_deletes_plain_name(tmp_path):
    (tmp_path / "a.mp4").write_bytes(b"x")
    assert hosting.unhost(Folder(tmp_path), "a.mp4") is True
    assert not (tmp_path / "a.mp4").exists()


@respx.mock(assert_all_mocked=True)
async def test_check_served_raises_on_404(respx_mock):
    respx_mock.get("https://x.test/a.png").mock(return_value=httpx.Response(404))
    async with httpx.AsyncClient() as c:
        with pytest.raises(ValueError, match="did not serve: HTTP 404"):
            await hosting.check_served("https://x.test/a.png", c)


@respx.mock(assert_all_mocked=True)
async def test_check_served_ok_sends_range_no_redirect(respx_mock):
    route = respx_mock.get("https://x.test/a.png").mock(return_value=httpx.Response(206))
    async with httpx.AsyncClient() as c:
        await hosting.check_served("https://x.test/a.png", c)
    assert route.calls[0].request.headers["range"] == "bytes=0-0"
    respx_mock.get("https://x.test/r.png").mock(
        return_value=httpx.Response(302, headers={"location": "https://x.test/a.png"})
    )
    async with httpx.AsyncClient() as c:
        with pytest.raises(ValueError, match="HTTP 302"):
            await hosting.check_served("https://x.test/r.png", c)


def test_hosted_file_is_world_readable(tmp_path):
    import stat as st
    a = tmp_path / "a.png"
    a.write_bytes(b"xyz")
    hosted = tmp_path / "h"
    hosted.mkdir()
    _host(a, hosted, "https://x.test")
    assert st.S_IMODE((hosted / _hosted_name(a)).stat().st_mode) == 0o644


def test_host_name_matches_written_bytes(tmp_path):
    a = tmp_path / "a.png"
    a.write_bytes(b"xyz")
    hosted = tmp_path / "h"
    hosted.mkdir()
    url = _host(a, hosted, "https://x.test")
    name = url.rsplit("/", 1)[1]
    assert name == hashlib.sha256((hosted / name).read_bytes()).hexdigest() + ".png"


def test_sweep_deletes_old_orphan_tmp_files(tmp_path):
    now = 10_000_000.0
    old, fresh = tmp_path / ".tmp-old", tmp_path / ".tmp-fresh"
    for p in (old, fresh):
        p.write_bytes(b"x")
    _old(old, 25 * 3600, now)
    _old(fresh, 3600, now)
    assert hosting.sweep(Folder(tmp_path), now) == [".tmp-old"]
    assert fresh.exists() and not old.exists()

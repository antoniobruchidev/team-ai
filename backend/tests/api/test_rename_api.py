from runs_helpers import save


def _rename(client, slug, name):
    return client.post(f"/api/workflows/{slug}/rename", json={"name": name})


def _make(client):
    wf = save(client, "Combo fees", [{"id": "st", "type": "storage", "config": {}}], [])
    base = client.app.state.settings.data_dir / "storage"
    (base / "combo-fees" / "st").mkdir(parents=True)
    (base / "combo-fees" / "st" / "a.txt").write_text("hi")
    return wf, base


def test_rename_moves_the_storage_folder(client):
    _, base = _make(client)
    r = _rename(client, "combo-fees", "Condo fees")
    assert r.status_code == 200 and r.json()["warnings"] == []
    assert not (base / "combo-fees").exists()
    assert (base / "condo-fees" / "st" / "a.txt").read_text() == "hi"
    assert client.get("/api/workflows/condo-fees/storage/st/files").json()["total"] == 1
    assert client.get("/api/storage/leftover").json() == []


def test_rename_without_storage_has_no_warning(client):
    save(client, "Plain", [], [])
    r = _rename(client, "plain", "Other")
    assert r.status_code == 200 and r.json()["warnings"] == []


def test_rename_refuses_when_the_new_name_left_storage_behind(client):
    _, base = _make(client)
    (base / "condo-fees" / "old").mkdir(parents=True)
    r = _rename(client, "combo-fees", "Condo fees")
    assert r.status_code == 409
    assert r.json()["detail"] == "a deleted workflow with that name left its history; pick another name"
    assert client.get("/api/workflows/combo-fees").status_code == 200
    assert (base / "combo-fees" / "st" / "a.txt").exists()


def test_a_failed_move_is_a_warning(client, monkeypatch):
    import pathlib
    _, base = _make(client)
    real = pathlib.Path.rename

    def boom(self, target):
        if self.name == "combo-fees" and self.parent.name == "storage":
            raise OSError("nope")
        return real(self, target)

    monkeypatch.setattr(pathlib.Path, "rename", boom)
    r = _rename(client, "combo-fees", "Condo fees")
    assert r.status_code == 200
    assert "storage files still under combo-fees" in r.json()["warnings"]

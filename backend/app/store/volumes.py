import json
import secrets
from pathlib import Path

from app.store.private_file import write_private_json


class VolumeRecord:
    """Which Podman named volume belongs to which (workflow slug, Storage node id).

    One JSON file, `{slug: {storage_node_id: volume_name}}`, replaced atomically with mode 600. A name is
    made once per entry; an entry whose volume is gone is never made again here."""

    def __init__(self, path: Path):
        self.path = path

    def _read(self) -> dict[str, dict[str, str]]:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text())

    def get(self, slug: str, node_id: str) -> str | None:
        return self._read().get(slug, {}).get(node_id)

    def make(self, slug: str, node_id: str, install_id: str) -> str:
        data = self._read()
        if node_id in data.get(slug, {}):
            raise ValueError(f"{slug}/{node_id} already has a volume")
        name = f"teamai-{install_id}-v-{secrets.token_hex(8)}"
        data.setdefault(slug, {})[node_id] = name
        write_private_json(self.path, data)
        return name

    def forget(self, slug: str, node_id: str) -> None:
        data = self._read()
        if node_id not in data.get(slug, {}):
            return
        del data[slug][node_id]
        if not data[slug]:
            del data[slug]
        write_private_json(self.path, data)

    def for_slug(self, slug: str) -> dict[str, str]:
        return dict(self._read().get(slug, {}))

    def rename_workflow(self, old: str, new: str) -> None:
        data = self._read()
        if data.get(new):
            raise ValueError(f"{new} already has volumes")
        if old not in data:
            return
        data[new] = data.pop(old)
        write_private_json(self.path, data)

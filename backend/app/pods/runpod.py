"""A small async client for the RunPod REST v2 API: the calls the pod manager needs."""

import json
from datetime import datetime, timezone

import httpx


_MAX_PAGES = 50  # a stuck cursor must not loop forever


class RunPodError(Exception):
    """A RunPod call failed. The message holds the status and the problem text, never the key."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class RunPodClient:
    def __init__(
        self, key: str, *, base: str = "https://api.runpod.io/v2",
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._base = base.rstrip("/")
        self._client = httpx.AsyncClient(
            transport=transport, timeout=30.0, headers={"Authorization": f"Bearer {key}"},
        )

    async def _call(self, method: str, path: str, *, ok_404: bool = False, **kw) -> httpx.Response | None:
        try:
            r = await self._client.request(method, f"{self._base}{path}", **kw)
        except RuntimeError:  # the client was closed under us
            raise RunPodError("runpod client closed") from None
        except httpx.HTTPError as e:
            # Never format the exception itself: some carry request details.
            raise RunPodError(f"runpod unreachable ({type(e).__name__})") from None
        if r.status_code == 404 and ok_404:
            return None
        if r.status_code >= 400:
            try:
                body = r.json()
            except ValueError:
                body = None
            parts = [str(body[k]) for k in ("title", "detail") if isinstance(body, dict) and body.get(k)]
            raise RunPodError(f"runpod HTTP {r.status_code}: {' - '.join(parts)}" if parts
                              else f"runpod HTTP {r.status_code}", r.status_code)
        return r

    @staticmethod
    def _json(r: httpx.Response) -> dict:
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise RunPodError("runpod returned a malformed response", r.status_code)
        return body

    async def create_pod(self, body: dict) -> dict:
        r = await self._call("POST", "/pods", json=body)
        return self._json(r)  # type: ignore[arg-type]

    @staticmethod
    def _template_items(r: httpx.Response) -> tuple[list[dict], dict]:
        """The items and pagination of a template list: {"templates": [...], "pagination": {...}}."""
        try:
            body = r.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and isinstance(body.get("templates"), list):
            items, page = body["templates"], body.get("pagination")
        elif isinstance(body, list):
            items, page = body, None
        else:
            # Only the status: the body can hold template env values.
            raise RunPodError("runpod returned a malformed response", r.status_code)
        return [t for t in items if isinstance(t, dict)], page if isinstance(page, dict) else {}

    async def list_templates(self) -> list[dict]:
        """The key's own templates, then RunPod's official catalog (where ComfyUI and the other
        RunPod templates live). An own template wins over a catalog entry with the same id."""
        own: list[dict] = []
        params: dict[str, str] = {}
        for _ in range(_MAX_PAGES):
            items, page = self._template_items(await self._call("GET", "/templates", params=params))  # type: ignore[arg-type]
            own.extend(items)
            cursor = page.get("nextCursor")
            if not page.get("hasNextPage") or not isinstance(cursor, str) or not cursor:
                break
            params["cursor"] = cursor
        else:
            raise RunPodError("runpod template list has too many pages")
        try:
            r = await self._call("GET", "/catalog/templates", params={"source": "official"})
        except RunPodError as e:
            raise RunPodError(f"catalog: {e}", e.status) from None
        catalog, _ = self._template_items(r)  # type: ignore[arg-type]  # no cursor: at most 100 items
        seen = {t.get("id") for t in own}
        return own + [t for t in catalog if t.get("id") not in seen]

    async def get_pod(self,pod_id: str) -> dict | None:
        r = await self._call("GET", f"/pods/{pod_id}", ok_404=True)
        return None if r is None else self._json(r)

    async def terminate(self, pod_id: str) -> None:
        await self._call("DELETE", f"/pods/{pod_id}", ok_404=True)

    async def list_pods(self, tags: dict[str, str]) -> list[dict]:
        params: dict[str, str] = {}
        if tags:
            params["filters"] = json.dumps({"tags": [{"key": k, "values": [v]} for k, v in tags.items()]})
        pods: list[dict] = []
        while True:
            body = self._json(await self._call("GET", "/pods", params=params))  # type: ignore[arg-type]
            pods.extend(body.get("pods") or [])
            page = body.get("pagination") or {}
            if not page.get("hasNextPage") or not page.get("nextCursor"):
                return pods
            params["cursor"] = page["nextCursor"]

    async def pod_billed(self, pod_id: str, since: float) -> float | None:
        start = datetime.fromtimestamp(since, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {"podId": pod_id, "bucketSize": "hour", "startTime": start}
        body = self._json(await self._call("GET", "/billing/pods", params=params))  # type: ignore[arg-type]
        records = [r for r in body.get("records") or [] if isinstance(r, dict) and r.get("podId") == pod_id]
        if not records:
            return None
        return float(sum(r.get("totalAmount") or 0 for r in records))

    async def aclose(self) -> None:
        await self._client.aclose()

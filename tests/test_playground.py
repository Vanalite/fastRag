"""Developer playground: traced search, overrides, analysis, chunk preview."""

import pytest

from fastrag.api.playground_routes import TUNABLE
from test_api import _bootstrap, client  # noqa: F401  (client is a fixture)

pytestmark = pytest.mark.db
PG = "/v1/admin/playground"


async def test_page_and_config(client, services):  # noqa: F811
    keys, *_ = await _bootstrap(client, services)
    r = await client.get("/playground")
    assert r.status_code == 200 and "fastRag" in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]

    cfg = (await client.get(f"{PG}/config", headers=keys["admin"])).json()
    assert set(cfg["profiles"]) == {"customer", "handoff_copilot", "internal_search"}
    assert {c["slug"] for c in cfg["collections"]} == {"docs", "listings"}
    assert "max_groups" not in cfg["tunable"] and "min_score" in cfg["tunable"]
    assert cfg["groups"] == ["public", "staff"] and cfg["providers"]["embedder"] == "hash"

    # Admin only: a non-admin staff key is refused everywhere.
    for method, path, kw in (
        ("get", f"{PG}/config", {}),
        ("post", f"{PG}/search", {"json": {"query": "x"}}),
        ("post", f"{PG}/analyze", {"json": {"text": "x"}}),
    ):
        r = await getattr(client, method)(path, headers=keys["staff"], **kw)
        assert r.status_code == 403, path


async def test_traced_search(client, services):  # noqa: F811
    keys, *_ = await _bootstrap(client, services)
    admin = keys["admin"]
    r = await client.post(f"{PG}/search", headers=admin, json={"query": "phí gửi ô tô", "profile": "internal_search"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passages"] and "gửi ô tô" in body["passages"][0]["text"]
    assert body["passages"][0]["id"] == body["candidates"][0]["id"]

    trace = body["trace"]
    assert trace["query"]["normalized"] == "phí gửi ô tô"
    statuses = {t["term"]: t["status"] for t in trace["keyword"]["terms"]}
    assert "used" in statuses.values(), statuses
    assert trace["keyword"]["results"] and trace["vector"]["results"]
    assert trace["reranker"] == "ok" and trace["profile"]["name"] == "internal_search"

    # Every candidate says whether it was returned, and the returned ones match `passages`.
    kept = [c["id"] for c in body["candidates"] if c["kept"]]
    assert kept == [p["id"] for p in body["passages"]]
    fields = {"passes_threshold", "relevant", "candidate_rank", "keyword_score"}
    assert all(fields <= set(c) for c in body["candidates"])

    # Playground runs stay out of the search log (it feeds reference questions).
    assert (await client.get("/v1/admin/search-logs", headers=admin)).json() == []


async def test_overrides_and_access(client, services):  # noqa: F811
    keys, *_ = await _bootstrap(client, services)
    admin = keys["admin"]
    q = {"query": "phí gửi ô tô", "profile": "internal_search"}

    r = await client.post(f"{PG}/search", headers=admin, json=q | {"overrides": {"min_score": 2.0}})
    body = r.json()
    assert r.status_code == 200 and body["passages"] == [] and body["trace"]["profile"]["min_score"] == 2.0
    assert body["candidates"] and not any(c["passes_threshold"] for c in body["candidates"])

    # The group ceiling is access control, not a knob.
    r = await client.post(f"{PG}/search", headers=admin, json=q | {"overrides": {"max_groups": ["staff"]}})
    assert r.status_code == 422 and "max_groups" in r.json()["error"]
    r = await client.post(f"{PG}/search", headers=admin, json=q | {"overrides": {"top_k": "many"}})
    assert r.status_code == 422

    # The customer profile still sees public content only.
    r = await client.post(
        f"{PG}/search", headers=admin, json={"query": "hoa hồng cho sale", "profile": "customer", "groups": ["staff"]}
    )
    assert r.json()["groups"] == [] and r.json()["candidates"] == []
    r = await client.post(f"{PG}/search", headers=admin, json={"query": "hoa hồng cho sale", "profile": "customer"})
    assert all("Hoa hồng" not in c["text"] for c in r.json()["candidates"])
    assert set(TUNABLE) >= {"min_score", "rrf_k", "keyword_postings_budget"}


async def test_analyze(client, services):  # noqa: F811
    keys, *_ = await _bootstrap(client, services)
    r = await client.post(f"{PG}/analyze", headers=keys["admin"], json={"text": "phi gui o to Quận 7"})
    assert r.status_code == 200, r.text
    body = r.json()
    terms = {t["term"]: t["df"] for t in body["terms"]}
    assert "~gui" in terms and terms["~gui"] >= 1
    assert "hcm-q7" in body["gazetteer_codes"] and "@hcm-q7" in terms
    assert "error" in body["values"]["price"]

    r = await client.post(f"{PG}/analyze", headers=keys["admin"], json={"text": "3,5 tỷ"})
    assert r.json()["values"]["price"] == {"value": 3_500_000_000, "per_m2": False}
    r = await client.post(f"{PG}/analyze", headers=keys["admin"], json={"text": "Quận 7"})
    assert r.json()["values"]["district"]["value"] == "hcm-q7"


async def test_chunk_preview(client, services):  # noqa: F811
    keys, *_ = await _bootstrap(client, services)
    admin = keys["admin"]
    doc = "# Guide\n\n" + "\n\n".join(f"## Part {i}\n" + "word " * 120 for i in range(4))
    r = await client.post(
        f"{PG}/chunk-preview",
        headers=admin,
        files={"file": ("guide.md", doc.encode(), "text/markdown")},
        data={"collection": "docs", "ingest": '{"chunking": {"strategy": "window", "target_tokens": 100}}'},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["file"] == "guide.md" and body["settings"]["strategy"] == "window"
    assert body["stats"]["chunks"] >= 4 and len(body["chunks"]) == body["stats"]["chunks"]

    bad = {"file": ("guide.md", doc.encode(), "text/markdown")}
    r = await client.post(f"{PG}/chunk-preview", headers=admin, files=bad, data={"ingest": "{nope"})
    assert r.status_code == 422 and "JSON" in r.json()["error"]
    r = await client.post(
        f"{PG}/chunk-preview", headers=admin, files=bad, data={"ingest": '{"chunking": {"strategy": "spiral"}}'}
    )
    assert r.status_code == 422
    # A path-like filename cannot escape the temporary directory.
    r = await client.post(
        f"{PG}/chunk-preview", headers=admin, files={"file": ("../../evil.md", b"# Hi\n\nText.", "text/markdown")}
    )
    assert r.status_code == 200 and r.json()["file"] == "evil.md"

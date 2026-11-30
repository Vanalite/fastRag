"""Developer playground API, used by the page at /playground.

Admin-only endpoints for trying retrieval and ingestion settings by hand:

- a search that returns every stage of the pipeline (query terms, both
  candidate lists, rerank scores, why each candidate was kept or dropped)
  and accepts temporary profile overrides;
- text analysis: normalization, segmentation, index terms and value parsing;
- chunk preview of an uploaded file with trial ingest settings.

Nothing here writes to the database or the search log. Access control is the
same as for /v1/search: the admin key's group ceiling and the profile's
`max_groups` still apply, and overrides cannot lift either.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, text

from fastrag.api.auth import Principal, require_admin, resolve_tenant, trace_id
from fastrag.api.common import collections_for, profile_and_groups
from fastrag.api.retrieval_routes import _uuids, passage_out
from fastrag.api.schemas import ProfileName, SearchFilters
from fastrag.db.engine import get_sessionmaker
from fastrag.db.models import Collection
from fastrag.ingest.bulk import preview_chunks
from fastrag.ingest.settings import IngestSettingsError, merge_settings, resolve_ingest
from fastrag.retrieval.profiles import BUILTIN, Profile
from fastrag.retrieval.search import SearchRequest, search
from fastrag.services import Services
from fastrag.text import values as V
from fastrag.text.vietnamese import (
    is_accentless,
    keyword_terms,
    normalize_query,
    normalize_text,
    query_words,
    segment,
)

router = APIRouter(prefix="/v1/admin/playground", tags=["playground"])

# Profile fields a developer may change per request. `name` and `max_groups`
# are left out: the group ceiling is access control, not a tuning knob.
TUNABLE = sorted(set(Profile.model_fields) - {"name", "max_groups"})


def _services(request: Request) -> Services:
    return request.app.state.services  # type: ignore[no-any-return]


def apply_overrides(profile: Profile, overrides: dict[str, Any] | None) -> Profile:
    if not overrides:
        return profile
    unknown = sorted(set(overrides) - set(TUNABLE))
    if unknown:
        raise HTTPException(422, f"cannot override {', '.join(unknown)}; tunable: {', '.join(TUNABLE)}")
    try:
        return Profile.model_validate(profile.model_dump() | overrides)
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors(include_url=False))
        raise HTTPException(422, f"invalid override: {problems}") from exc


@router.get("/config")
async def playground_config(
    request: Request,
    principal: Principal = Depends(require_admin),
    x_tenant: str | None = Header(default=None),
) -> dict[str, Any]:
    """Everything the page needs to build its forms."""
    services = _services(request)
    async with get_sessionmaker()() as s:
        tid = await resolve_tenant(s, principal, x_tenant)
        cols = list((await s.execute(select(Collection).where(Collection.tenant_id == tid))).scalars())
    reranker = services.reranker
    return {
        "profiles": {name: p.model_dump() for name, p in BUILTIN.items()},
        "tunable": TUNABLE,
        "groups": list(principal.allowed_groups),
        "collections": [
            {
                "slug": c.slug,
                "name": c.name,
                "type": c.type,
                "trial": bool((c.settings or {}).get("trial_of")),
                "profile_overrides": (c.settings or {}).get("profiles") or {},
                "ingest": (c.settings or {}).get("ingest") or {},
            }
            for c in sorted(cols, key=lambda c: c.slug)
        ],
        "providers": {
            "embedder": services.embedder.model,
            "reranker": getattr(reranker, "name", None) if reranker else None,
            "segmenter": services.settings.segmenter,
            "llms": sorted(services.llms),
        },
    }


class PlaygroundSearch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    profile: ProfileName = "internal_search"
    collections: list[str] | None = None
    groups: list[str] | None = None
    top_k: int | None = Field(default=None, ge=1, le=50)
    filters: SearchFilters | None = None
    overrides: dict[str, Any] | None = Field(default=None, description="Temporary profile values, e.g. min_score.")


@router.post("/search")
async def playground_search(
    body: PlaygroundSearch,
    request: Request,
    principal: Principal = Depends(require_admin),
    x_tenant: str | None = Header(default=None),
) -> dict[str, Any]:
    """/v1/search with the full pipeline trace and every reranked candidate,
    including the ones the profile's thresholds dropped."""
    services = _services(request)
    async with get_sessionmaker()() as session:
        tenant_id = await resolve_tenant(session, principal, x_tenant)
        cols = await collections_for(session, tenant_id, body.collections, "documents")
    profile, groups = profile_and_groups(principal, body.profile, body.groups, cols)
    profile = apply_overrides(profile, body.overrides)
    slug_by_id = {c.id: c.slug for c in cols}
    req = SearchRequest(
        tenant_id=tenant_id,
        collection_ids=[c.id for c in cols],
        query=body.query,
        groups=groups,
        profile=profile,
        top_k=body.top_k,
        document_ids=_uuids(body.filters.document_ids if body.filters else None, "document id"),
        metadata=body.filters.metadata if body.filters else None,
        trace=True,
    )
    result = await search(get_sessionmaker(), services, req)
    trace = result.trace or {}
    decisions = trace.pop("decisions", {})
    candidates = []
    for rank, p in enumerate(result.candidates or [], start=1):
        out = passage_out(p, slug_by_id, profile).model_dump()
        out["keyword_score"] = round(p.keyword_score, 4) if p.keyword_score is not None else None
        out["candidate_rank"] = rank
        out |= decisions.get(p.chunk_id, {})
        candidates.append(out)
    return {
        "trace_id": trace_id(request),
        "profile": body.profile,
        "groups": groups,
        "collections": [c.slug for c in cols],
        "passages": [passage_out(p, slug_by_id, profile).model_dump() for p in result.passages],
        "candidates": candidates,
        "signals": result.signals,
        "timings_ms": result.timings_ms,
        "trace": trace,
    }


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=20_000)
    collections: list[str] | None = Field(default=None, description="Look up document frequencies here.")


def _try(fn: Any, value: str) -> dict[str, Any]:
    try:
        out = fn(value)
    except ValueError as exc:
        return {"error": str(exc)}
    if isinstance(out, V.Price):
        return {"value": out.vnd, "per_m2": out.per_m2}
    if isinstance(out, V.District):
        return {"value": out.code, "city": out.city, "name": out.name, "parent": out.parent}
    return {"value": out}


@router.post("/analyze")
async def analyze_text(
    body: AnalyzeRequest,
    request: Request,
    principal: Principal = Depends(require_admin),
    x_tenant: str | None = Header(default=None),
) -> dict[str, Any]:
    """How a text is normalized and indexed, and how the value parsers read
    it. Index time and query time use these same functions."""
    services = _services(request)
    seg = services.settings.segmenter
    gaz = services.gazetteer
    cleaned, enc = normalize_text(body.text)
    q = normalize_query(body.text)
    codes = gaz.find_in_text(q)
    terms = keyword_terms(q, seg, ["@" + c for c in codes])

    dfs: dict[str, int] = {}
    chunks = 0
    async with get_sessionmaker()() as s:
        tid = await resolve_tenant(s, principal, x_tenant)
        cols = await collections_for(s, tid, body.collections, "documents")
        if cols and terms.freqs:
            ids = [c.id for c in cols]
            rows = await s.execute(
                text(
                    "SELECT term, SUM(df) AS df FROM term_stats "
                    "WHERE collection_id = ANY(:cids) AND term = ANY(:terms) GROUP BY term"
                ),
                {"cids": ids, "terms": list(terms.freqs)},
            )
            dfs = {r.term: int(r.df) for r in rows}
            total = await s.execute(
                text("SELECT COALESCE(SUM(chunk_count), 0) FROM collection_stats WHERE collection_id = ANY(:c)"),
                {"c": ids},
            )
            chunks = int(total.scalar_one())

    def district(v: str) -> V.District:
        return gaz.district(v)

    return {
        "segmenter": seg,
        "ingest_normalized": cleaned,
        "encoding": {"detected": enc.encoding, "converted": enc.converted},
        "query_normalized": q,
        "changed_by_normalization": q != body.text.strip(),
        "accentless": is_accentless(q),
        "segments": segment(q, seg),
        "content_words": query_words(q, seg),
        "gazetteer_codes": codes,
        "collections": [c.slug for c in cols],
        "collection_chunks": chunks,
        "terms": [
            {"term": t, "freq": f, "df": dfs.get(t, 0)}
            for t, f in sorted(terms.freqs.items(), key=lambda kv: (dfs.get(kv[0], 0), kv[0]))
        ],
        "term_length": terms.length,
        "values": {
            "price": _try(V.parse_price, body.text),
            "area_m2": _try(V.parse_area, body.text),
            "bedrooms": _try(V.parse_bedrooms, body.text),
            "direction": _try(V.parse_direction, body.text),
            "district": _try(district, body.text),
            "ward": _try(V.normalize_ward, body.text),
        },
    }


@router.post("/chunk-preview")
async def chunk_preview(
    request: Request,
    file: UploadFile = File(...),
    collection: str | None = Form(default=None, description="Start from this collection's settings."),
    ingest: str | None = Form(default=None, description='Ingest overrides as JSON, e.g. {"chunking": {...}}.'),
    with_context: bool = Form(default=False),
    principal: Principal = Depends(require_admin),
    x_tenant: str | None = Header(default=None),
) -> dict[str, Any]:
    """How a file would be chunked. Writes nothing; with `with_context` the
    first chunks get their context header (calls the LLM in llm mode)."""
    services = _services(request)
    limit = services.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"file larger than {services.settings.max_upload_mb} MB")
    if not data:
        raise HTTPException(422, "empty file")
    try:
        patch = json.loads(ingest) if ingest and ingest.strip() else None
    except json.JSONDecodeError as exc:
        raise HTTPException(422, f"ingest overrides are not valid JSON: {exc.msg}") from exc
    if patch is not None and not isinstance(patch, dict):
        raise HTTPException(422, "ingest overrides must be a JSON object")

    base: dict[str, Any] = {}
    if collection:
        async with get_sessionmaker()() as s:
            tid = await resolve_tenant(s, principal, x_tenant)
            base = dict((await collections_for(s, tid, [collection], "documents"))[0].settings or {})
    settings = merge_settings(base, {"ingest": patch}) if patch else base
    try:
        cfg = resolve_ingest(settings, services, strict=patch is not None)
    except IngestSettingsError as exc:
        raise HTTPException(422, str(exc)) from exc

    filename = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    if filename in ("", ".", ".."):
        filename = "upload.txt"
    with tempfile.TemporaryDirectory(prefix="fastrag-preview-") as tmp:
        path = Path(tmp) / filename
        path.write_bytes(data)
        try:
            out = await preview_chunks(services, cfg, path, with_context=with_context, context_limit=10)
        except ValueError as exc:  # includes UnsupportedFile
            raise HTTPException(422, str(exc)) from exc
    out["file"] = filename
    return out

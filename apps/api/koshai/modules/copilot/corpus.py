"""Versioned regulatory corpus (6A): loading, retrieval, curation.

* The shared corpus is global and tenant-READ-ONLY. It is written only by the owner role
  from reviewed seed files in ``koshai/db/seeds/corpus/*.json``::

      python -m koshai.modules.copilot.corpus        # as part of a deploy, next to `koshai migrate`

  ``ensure_loaded(c)`` does the same lazily on first use when the process knows the owner
  connection (dev, tests, single-box deployments); otherwise answers honestly report that
  the corpus is not loaded.
* Retrieval is date- and jurisdiction-filtered. Regime isolation falls out of the effective
  dates: a 1961-Act chunk ends on 31 Mar 2026 and a 2025-Act chunk starts on 1 Apr 2026, so a
  question about one tax year can only see one Act; a cross-year question gets one labelled
  side per year.
* A workspace's own CA can attest (confirm / dispute) a chunk. That changes the grounding
  badge inside that workspace only; the shared row is never tenant-writable.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import psycopg
from pydantic import BaseModel, Field

from koshai.ai.gateway import AIError
from koshai.ai.offline import hashed_embedding
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Invalid, NotFound, Unavailable
from koshai.modules.copilot.common import clamp, india_fy_end

SEED_DIR = Path(__file__).resolve().parents[2] / "db" / "seeds" / "corpus"

# --- tuning (not statutory) ------------------------------------------------------------------
TOP_K = 4                    # chunks per side of an answer
CANDIDATES = 40              # SQL shortlist re-ranked in Python
MIN_COVERAGE = 0.34          # share of the question's content words a chunk must cover ...
MIN_VECTOR = 0.30            # ... unless its embedding is this close
STATE_BOOST = 0.15
STRONG_FIELD_WEIGHT = 2      # a hit in title / section / keywords counts double

REGIME_LABELS = {
    "ITA_1961": "Income-tax Act, 1961 (tax years up to FY 2025-26)",
    "ITA_2025": "Income-tax Act, 2025 (tax year 2026-27 onwards)",
    "GST": "GST law", "LABOUR_CODES": "Labour Codes (from 21 Nov 2025)", "LEGACY_LABOUR": "Legacy labour Acts",
    "STATE_LABOUR": "State labour law", "COMPANIES_ACT": "Companies Act, 2013", "LLP_ACT": "LLP Act, 2008",
    "FEMA": "FEMA", "DPIIT": "DPIIT", "ACCOUNTING": "Accounting standards",
}

STATE_NAMES: dict[str, str] = {
    "karnataka": "KA", "bengaluru": "KA", "bangalore": "KA", "maharashtra": "MH", "mumbai": "MH", "pune": "MH",
    "tamil nadu": "TN", "chennai": "TN", "telangana": "TS", "hyderabad": "TS", "delhi": "DL", "gujarat": "GJ",
    "kerala": "KL", "west bengal": "WB", "kolkata": "WB", "uttar pradesh": "UP", "haryana": "HR", "gurugram": "HR",
    "rajasthan": "RJ", "punjab": "PB", "andhra pradesh": "AP", "madhya pradesh": "MP", "odisha": "OD", "bihar": "BR",
    "goa": "GA", "assam": "AS",
}

_WORD = re.compile(r"[a-z0-9]+")
_GENERIC = frozenset(
    "the a an of to in on for and or is are was were be been it this that with as by at from any all not no yes if "
    "than then what which how when who why where my our we i you me us do does did need needs tell show give about "
    "please can could should would will shall have has had much many apply applies applicable now current currently "
    "year years fy company companies business rule rules section sections act acts law laws tax taxes india indian "
    "between compare comparison versus vs under there their they get got must may also into per each".split())


# =============================================================================================
# Seed files
# =============================================================================================


def read_seeds(seed_dir: Path | None = None) -> tuple[list[dict[str, Any]], str]:
    """Flatten the seed files into chunk dicts (document fields folded in) + a content fingerprint."""
    directory = seed_dir or SEED_DIR
    chunks: list[dict[str, Any]] = []
    digest = hashlib.sha256()
    if not directory.exists():
        return [], digest.hexdigest()
    for path in sorted(directory.glob("*.json")):
        raw = path.read_bytes()
        digest.update(path.name.encode())
        digest.update(raw)
        payload = json.loads(raw.decode("utf-8"))
        for block in payload if isinstance(payload, list) else [payload]:
            doc, defaults = block["document"], block.get("defaults", {})
            for item in block["chunks"]:
                merged = {**defaults, **item}
                status = merged.get("verification_status", "unverified")
                if not merged.get("source_ref"):
                    raise ValueError(f"corpus chunk {merged.get('key')} has no source_ref")
                chunks.append({
                    "document": {"slug": doc["slug"], "title": doc["title"], "authority": doc["authority"],
                                 "regime": doc["regime"], "act_or_rule": doc["act_or_rule"],
                                 "source_url": doc.get("source_url"), "version": int(doc.get("version", 1))},
                    "chunk_key": merged["key"], "version": int(merged.get("version", 1)), "topic": merged["topic"],
                    "authority": merged.get("authority", doc["authority"]),
                    "regime": merged.get("regime", doc["regime"]),
                    "act_or_rule": merged.get("act_or_rule", doc["act_or_rule"]),
                    "section_ref": merged["section_ref"], "title": merged["title"], "content": merged["content"],
                    "keywords": merged.get("keywords", ""), "notes": merged.get("notes"),
                    "jurisdiction_state": merged.get("jurisdiction_state", "IN"),
                    "effective_from": merged["effective_from"], "effective_to": merged.get("effective_to"),
                    "source_ref": merged["source_ref"], "source_url": merged.get("source_url", doc.get("source_url")),
                    "verification_status": status,
                    "conflicting_rulings": bool(merged.get("conflicting_rulings", False)),
                })
    keys = [c["chunk_key"] for c in chunks]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate chunk keys in corpus seed files")
    return chunks, digest.hexdigest()


def embedding_text(chunk: dict[str, Any]) -> str:
    return f"{chunk['title']}. {chunk['act_or_rule']} {chunk['section_ref']}. {chunk['keywords']}. {chunk['content']}"


def _vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vector) + "]"


def load_seeds(conn: psycopg.Connection[Any], *, embeddings: dict[str, list[float]] | None = None,
               provider: str = "offline", seed_dir: Path | None = None) -> int:
    """Upsert the reviewed seed corpus. Run as ``koshai_owner`` inside a transaction. Idempotent.

    * a chunk is only replaced by a seed with a higher ``version``; the old row is kept as history;
    * ``verification_status`` already stored for the same version is never overwritten (a
      reviewer's 'verified' survives reloads);
    * embeddings are (re)written when missing or produced by a different provider.

    ``embeddings`` maps chunk_key -> 768-dim vector from ``c.ai.embed(kind="document")``; without
    it the deterministic offline embedding is used.
    """
    chunks, fingerprint = read_seeds(seed_dir)
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('koshai.copilot.corpus'))")
    changed = 0
    for chunk in chunks:
        doc = chunk["document"]
        row = conn.execute(
            "INSERT INTO regulatory_documents (slug, title, authority, regime, act_or_rule, source_url, version) "
            "VALUES (%(slug)s, %(title)s, %(authority)s, %(regime)s, %(act_or_rule)s, %(source_url)s, %(version)s) "
            "ON CONFLICT (slug) DO UPDATE SET title = EXCLUDED.title, authority = EXCLUDED.authority, "
            " regime = EXCLUDED.regime, act_or_rule = EXCLUDED.act_or_rule, source_url = EXCLUDED.source_url, "
            " version = GREATEST(regulatory_documents.version, EXCLUDED.version), loaded_at = now() RETURNING id", doc,
        ).fetchone()
        assert row is not None
        document_id = row[0] if not isinstance(row, dict) else row["id"]
        vector = (embeddings or {}).get(chunk["chunk_key"])
        chunk_provider = provider if vector is not None else "offline"
        literal = _vector_literal(vector if vector is not None else hashed_embedding(embedding_text(chunk)))
        current = conn.execute(
            "SELECT id, version, embedding_provider, embedding IS NULL FROM regulatory_chunks "
            "WHERE chunk_key = %s AND is_current", (chunk["chunk_key"],)).fetchone()
        if current is not None:
            cur_id, cur_version, cur_provider, no_vector = (
                tuple(current.values()) if isinstance(current, dict) else current)
            if cur_version >= chunk["version"]:
                if no_vector or cur_provider != chunk_provider:
                    conn.execute("UPDATE regulatory_chunks SET embedding = %s::vector, embedding_provider = %s WHERE id = %s",
                                 (literal, chunk_provider, cur_id))
                    changed += 1
                continue
            conn.execute("UPDATE regulatory_chunks SET is_current = false, verification_status = 'superseded' WHERE id = %s",
                         (cur_id,))
        conn.execute(
            "INSERT INTO regulatory_chunks (document_id, chunk_key, version, topic, authority, regime, act_or_rule, "
            " section_ref, title, content, keywords, notes, jurisdiction_state, effective_from, effective_to, source_ref, "
            " source_url, verification_status, conflicting_rulings, embedding, embedding_provider) "
            "VALUES (%(document_id)s, %(chunk_key)s, %(version)s, %(topic)s, %(authority)s, %(regime)s, %(act_or_rule)s, "
            " %(section_ref)s, %(title)s, %(content)s, %(keywords)s, %(notes)s, %(jurisdiction_state)s, %(effective_from)s, "
            " %(effective_to)s, %(source_ref)s, %(source_url)s, %(verification_status)s, %(conflicting_rulings)s, "
            " %(embedding)s::vector, %(embedding_provider)s)",
            {**{k: v for k, v in chunk.items() if k != "document"}, "document_id": document_id,
             "embedding": literal, "embedding_provider": chunk_provider})
        changed += 1
    count = conn.execute("SELECT count(*) FROM regulatory_chunks WHERE is_current").fetchone()
    assert count is not None
    total = count[0] if not isinstance(count, dict) else count["count"]
    conn.execute(
        "INSERT INTO regulatory_corpus_state (singleton, fingerprint, embedding_provider, chunk_count) "
        "VALUES (true, %s, %s, %s) ON CONFLICT (singleton) DO UPDATE SET fingerprint = EXCLUDED.fingerprint, "
        " embedding_provider = EXCLUDED.embedding_provider, chunk_count = EXCLUDED.chunk_count, loaded_at = now()",
        (fingerprint, provider if embeddings is not None else "offline", total))
    return changed


def _load_as_owner(owner_url: str, embeddings: dict[str, list[float]] | None, provider: str) -> int:
    with psycopg.connect(owner_url, autocommit=True) as conn, conn.transaction():
        conn.execute("SET LOCAL ROLE koshai_owner")
        return load_seeds(conn, embeddings=embeddings, provider=provider)


async def embed_seeds(c: Container) -> tuple[dict[str, list[float]] | None, str]:
    """Embed every seed chunk through the gateway. Falls back to the offline embedding on failure."""
    chunks, _ = read_seeds()
    if not chunks:
        return None, "offline"
    try:
        vectors = await c.ai.embed([embedding_text(ch) for ch in chunks], kind="document")
    except AIError:
        return None, "offline"
    if len(vectors) != len(chunks) or any(len(v) != 768 for v in vectors):
        return None, "offline"
    return {ch["chunk_key"]: v for ch, v in zip(chunks, vectors, strict=True)}, c.ai.provider


_state: dict[str, Any] = {"checked": None, "status": None}
_lock = asyncio.Lock()


async def corpus_state(tx: Tx) -> dict[str, Any] | None:
    return await tx.fetch_one("SELECT fingerprint, embedding_provider, chunk_count, loaded_at FROM regulatory_corpus_state")


async def ensure_loaded(c: Container, *, force: bool = False) -> dict[str, Any]:
    """Make sure the seed corpus is in the database. Cheap after the first call in a process."""
    _, fingerprint = read_seeds()
    marker = (fingerprint, c.ai.provider, id(c.db))
    if not force and _state["checked"] == marker and _state["status"] is not None:
        return _state["status"]  # type: ignore[no-any-return]
    async with _lock:
        async with c.db.system() as tx:
            row = await corpus_state(tx)
        if not force and row is not None and row["fingerprint"] == fingerprint and (
                row["embedding_provider"] == c.ai.provider or _state["checked"] == marker):
            status = {"loaded": True, "chunks": row["chunk_count"], "embedding_provider": row["embedding_provider"],
                      "loaded_at": row["loaded_at"], "changed": 0}
        elif not c.settings.owner_database_url:
            status = {"loaded": row is not None, "chunks": row["chunk_count"] if row else 0,
                      "embedding_provider": row["embedding_provider"] if row else None,
                      "loaded_at": row["loaded_at"] if row else None, "changed": 0,
                      "stale": True,
                      "reason": "The regulatory corpus is not up to date and this process cannot load it. "
                                "Run `python -m koshai.modules.copilot.corpus` with the owner database URL."}
        else:
            embeddings, provider = await embed_seeds(c)
            changed = await asyncio.to_thread(_load_as_owner, c.settings.owner_database_url, embeddings, provider)
            async with c.db.system() as tx:
                row = await corpus_state(tx)
            assert row is not None
            status = {"loaded": True, "chunks": row["chunk_count"], "embedding_provider": row["embedding_provider"],
                      "loaded_at": row["loaded_at"], "changed": changed}
        _state["checked"], _state["status"] = marker, status
        return status


# =============================================================================================
# Query analysis
# =============================================================================================


@dataclass(frozen=True, slots=True)
class Side:
    """One slice of law an answer may draw on: a tax year, a named Act, or 'as of today'."""

    label: str | None
    date_from: date | None
    date_to: date | None
    regimes: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class LegalQuery:
    text: str
    sides: tuple[Side, ...]
    states: tuple[str, ...]
    tokens: tuple[str, ...] = field(default_factory=tuple)

    @property
    def comparison(self) -> bool:
        return len(self.sides) > 1


_FY = re.compile(r"(?<![0-9])(20[0-9]{2})\s*[-–/]\s*(?:20)?([0-9]{2})(?![0-9])")
_AY = re.compile(r"\b(?:a\.?y\.?|assessment\s+year)\s*[- ]?\s*(20[0-9]{2})\s*[-–/]\s*(?:20)?([0-9]{2})(?![0-9])", re.I)
_ACT_1961 = re.compile(r"\b(?:act,?\s*(?:of\s*)?1961|1961\s*act|old\s+(?:income[- ]tax\s+)?(?:act|law))\b", re.I)
_ACT_2025 = re.compile(r"\b(?:act,?\s*(?:of\s*)?2025|2025\s*act|new\s+(?:income[- ]tax\s+)?(?:act|law))\b", re.I)


def query_tokens(text: str) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for tok in _WORD.findall(text.lower()):
        if len(tok) > 1 and tok not in _GENERIC and not re.fullmatch(r"20[0-9]{2}|[0-9]{1,2}", tok):
            seen.setdefault(tok, None)
    return tuple(seen)


def states_in(text: str) -> tuple[str, ...]:
    lowered = text.lower()
    found: dict[str, None] = {}
    for name, code in STATE_NAMES.items():
        if re.search(rf"\b{re.escape(name)}\b", lowered):
            found.setdefault(code, None)
    return tuple(found)


def analyse(question: str, *, as_of: date, default_state: str | None) -> LegalQuery:
    """Work out which tax years / Acts / States a question is about. Pure and deterministic."""
    text = question
    if re.search(r"\bgst\b", text, re.I) and re.search(r"\b(?:claim|get\s+back|set\s*off|avail|credit)\w*\b", text, re.I):
        text += " (input tax credit ITC eligibility)"     # what "can I claim GST on this?" is called in the Act
    ay_years = {int(m.group(1)) - 1 for m in _AY.finditer(text)}
    without_ay = _AY.sub(" ", text)
    years: set[int] = set(ay_years)
    for m in _FY.finditer(without_ay):
        start, end = int(m.group(1)), int(m.group(2))
        if (start + 1) % 100 == end:
            years.add(start)
    sides: list[Side] = []
    if years:
        for year in sorted(years):
            start = date(year, 4, 1)
            sides.append(Side(f"FY {year}-{(year + 1) % 100:02d}", start, india_fy_end(start)))
    else:
        old, new = bool(_ACT_1961.search(text)), bool(_ACT_2025.search(text))
        if old:
            sides.append(Side(REGIME_LABELS["ITA_1961"], None, None, ("ITA_1961",)))
        if new:
            sides.append(Side(REGIME_LABELS["ITA_2025"], None, None, ("ITA_2025",)))
        if not sides:
            sides.append(Side(None, as_of, as_of))
    mentioned = states_in(text)
    states = mentioned or ((default_state.upper(),) if default_state else ())
    return LegalQuery(text=text, sides=tuple(sides), states=tuple(states), tokens=query_tokens(text))


# =============================================================================================
# Retrieval
# =============================================================================================

_CHUNK_COLUMNS = (
    "c.id, c.chunk_key, c.version, c.topic, c.authority, c.regime, c.act_or_rule, c.section_ref, c.title, c.content, "
    "c.keywords, c.notes, c.jurisdiction_state, c.effective_from, c.effective_to, c.source_ref, c.source_url, "
    "c.verification_status, c.conflicting_rulings, c.embedding_provider, "
    "att.status AS attestation_status, att.reviewer_name AS attested_reviewer, att.created_at AS attested_at")
_ATTESTATION_JOIN = (
    "LEFT JOIN LATERAL (SELECT a.status, a.reviewer_name, a.created_at FROM copilot_chunk_attestations a "
    " WHERE a.org_id = app.current_org() AND a.chunk_key = c.chunk_key AND a.chunk_version = c.version "
    " ORDER BY a.created_at DESC LIMIT 1) att ON true ")


def effective_status(row: dict[str, Any]) -> str:
    """verified | attested (this workspace's CA confirmed) | disputed | unverified | stale | superseded."""
    if row.get("attestation_status") == "disputed":
        return "disputed"
    if row["verification_status"] == "verified":
        return "verified"
    if row.get("attestation_status") == "confirmed" and row["verification_status"] == "unverified":
        return "attested"
    return str(row["verification_status"])


def citation(row: dict[str, Any], *, side: str | None = None, score: float | None = None) -> dict[str, Any]:
    out = {
        "chunk_id": row["id"], "chunk_key": row["chunk_key"], "version": row["version"], "topic": row["topic"],
        "authority": row["authority"], "regime": row["regime"], "regime_label": REGIME_LABELS.get(row["regime"], row["regime"]),
        "act_or_rule": row["act_or_rule"], "section_ref": row["section_ref"], "title": row["title"],
        "jurisdiction_state": row["jurisdiction_state"], "effective_from": row["effective_from"],
        "effective_to": row["effective_to"], "source_ref": row["source_ref"], "source_url": row["source_url"],
        "verification_status": row["verification_status"], "effective_status": effective_status(row),
        "conflicting_rulings": row["conflicting_rulings"], "notes": row["notes"], "side": side,
    }
    if score is not None:
        out["score"] = round(score, 4)
    return out


def _coverage(tokens: tuple[str, ...], row: dict[str, Any]) -> tuple[float, bool]:
    if not tokens:
        return 0.0, False
    strong = set(_WORD.findall(f"{row['title']} {row['section_ref']} {row['keywords']} {row['topic']}".lower()))
    weak = set(_WORD.findall(f"{row['act_or_rule']} {row['content']}".lower()))
    hits = 0.0
    any_strong = False
    for tok in tokens:
        if tok in strong:
            hits += 1.0
            any_strong = True
        elif tok in weak:
            hits += 1.0 / STRONG_FIELD_WEIGHT
    return hits / len(tokens), any_strong


async def _query_vector(c: Container, tx: Tx, text: str) -> tuple[str | None, str | None]:
    """Embed the question with whatever produced the stored vectors; ``None`` disables vector search."""
    state = await corpus_state(tx)
    provider = state["embedding_provider"] if state else None
    if provider is None:
        return None, None
    if provider == "offline":
        return _vector_literal(hashed_embedding(text)), provider
    if provider != c.ai.provider:
        return None, provider
    try:
        vectors = await c.ai.embed([text], kind="query")
    except AIError:
        return None, provider
    if not vectors or len(vectors[0]) != 768:
        return None, provider
    return _vector_literal(vectors[0]), provider


async def retrieve(c: Container, tx: Tx, query: LegalQuery, *, k: int = TOP_K) -> list[dict[str, Any]]:
    """Hybrid search (cosine on pgvector + keyword coverage), filtered by date, State and regime per side.

    Returns citations (with ``content`` for composing the answer) labelled with their side.
    Chunks below the relevance floor are dropped: no grounding is better than a wrong citation.
    """
    if not query.tokens:
        return []
    vector, provider = await _query_vector(c, tx, query.text)
    tsquery = " | ".join(t for t in query.tokens if t.isalnum())
    jurisdictions = ["IN", *[f"IN-{s}" for s in query.states]]
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, str | None]] = set()
    for side in query.sides:
        rows = await tx.fetch_all(
            f"SELECT {_CHUNK_COLUMNS}, "  # noqa: S608 - constant column list
            " CASE WHEN %(qv)s::text IS NULL OR c.embedding IS NULL OR c.embedding_provider IS DISTINCT FROM %(prov)s "
            "      THEN 0 ELSE 1 - (c.embedding <=> %(qv)s::vector) END AS vec, "
            " CASE WHEN %(tsq)s = '' THEN 0 ELSE ts_rank(c.search, to_tsquery('english', %(tsq)s)) END AS kw "
            f"FROM regulatory_chunks c {_ATTESTATION_JOIN}"
            "WHERE c.is_current AND c.verification_status <> 'superseded' "
            "AND (%(to)s::date IS NULL OR c.effective_from <= %(to)s) "
            "AND (%(from)s::date IS NULL OR c.effective_to IS NULL OR c.effective_to >= %(from)s) "
            "AND c.jurisdiction_state = ANY(%(j)s) "
            "AND (%(regimes)s::text[] IS NULL OR c.regime = ANY(%(regimes)s)) "
            "ORDER BY (CASE WHEN %(qv)s::text IS NULL OR c.embedding IS NULL OR c.embedding_provider IS DISTINCT FROM %(prov)s "
            "               THEN 0 ELSE 1 - (c.embedding <=> %(qv)s::vector) END) "
            "       + (CASE WHEN %(tsq)s = '' THEN 0 ELSE ts_rank(c.search, to_tsquery('english', %(tsq)s)) END) DESC, "
            " c.chunk_key LIMIT %(n)s",
            {"qv": vector, "prov": provider, "tsq": tsquery, "to": side.date_to, "from": side.date_from,
             "j": jurisdictions, "regimes": list(side.regimes) if side.regimes else None, "n": CANDIDATES})
        ranked: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            coverage, strong = _coverage(query.tokens, row)
            vec = float(row["vec"] or 0.0)
            if not ((coverage >= MIN_COVERAGE and strong) or vec >= MIN_VECTOR):
                continue
            score = 0.5 * min(1.0, coverage) + 0.5 * max(0.0, vec)
            if row["jurisdiction_state"] != "IN":
                score += STATE_BOOST
            ranked.append((score, row))
        ranked.sort(key=lambda item: (-item[0], item[1]["chunk_key"]))
        for score, row in ranked[:k]:
            if (row["id"], side.label) in seen:
                continue
            seen.add((row["id"], side.label))
            out.append({**citation(row, side=side.label, score=score), "content": row["content"]})
    return out


async def cite_topic(tx: Tx, topic: str, *, on: date, state: str | None = None) -> dict[str, Any] | None:
    """The chunk on file for a known topic on a date (State-specific first). Used by scans and simulations."""
    jurisdictions = ["IN"] + ([f"IN-{state.upper()}"] if state else [])
    row = await tx.fetch_one(
        f"SELECT {_CHUNK_COLUMNS} FROM regulatory_chunks c {_ATTESTATION_JOIN}"  # noqa: S608
        "WHERE c.is_current AND c.topic = %(t)s AND c.effective_from <= %(d)s "
        "AND (c.effective_to IS NULL OR c.effective_to >= %(d)s) AND c.jurisdiction_state = ANY(%(j)s) "
        "ORDER BY (c.jurisdiction_state <> 'IN') DESC, c.effective_from DESC, c.chunk_key LIMIT 1",
        {"t": topic, "d": on, "j": jurisdictions})
    return citation(row) if row else None


async def search_notes(tx: Tx, query: LegalQuery, *, k: int = 2) -> list[dict[str, Any]]:
    """Workspace-private notes that match the question. Untrusted text: shown as notes, never as law."""
    tsquery = " | ".join(t for t in query.tokens if t.isalnum())
    if not tsquery:
        return []
    rows = await tx.fetch_all(
        "SELECT id, title, content, topic, created_at FROM copilot_notes "
        "WHERE org_id = app.current_org() AND search @@ to_tsquery('english', %(q)s) "
        "ORDER BY ts_rank(search, to_tsquery('english', %(q)s)) DESC, created_at DESC LIMIT 10", {"q": tsquery})
    out = []
    for row in rows:
        words = set(_WORD.findall(f"{row['title']} {row['content']}".lower()))
        if sum(1 for t in query.tokens if t in words) / len(query.tokens) >= MIN_COVERAGE:
            out.append(row)
    return out[:k]


# =============================================================================================
# Curation
# =============================================================================================


class AttestationIn(BaseModel):
    status: str = Field(pattern=r"^(confirmed|disputed)$")
    reviewer_name: str = Field(min_length=2, max_length=160)
    icai_membership_no: str = Field(pattern=r"^[0-9]{5,6}$")
    note: str | None = Field(default=None, max_length=2000)


class NoteIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=8000)
    topic: str | None = Field(default=None, max_length=80)


async def list_chunks(tx: Tx, *, regime: str | None = None, topic: str | None = None, state: str | None = None,
                      q: str | None = None, on: date | None = None, include_history: bool = False,
                      limit: int = 200, offset: int = 0) -> dict[str, Any]:
    page = clamp(limit, offset, cap=500)
    tokens = query_tokens(q) if q else ()
    rows = await tx.fetch_all(
        f"SELECT {_CHUNK_COLUMNS}, c.is_current, count(*) OVER () AS total "  # noqa: S608
        f"FROM regulatory_chunks c {_ATTESTATION_JOIN}"
        "WHERE (%(hist)s OR c.is_current) AND (%(regime)s::text IS NULL OR c.regime = %(regime)s) "
        "AND (%(topic)s::text IS NULL OR c.topic = %(topic)s) "
        "AND (%(state)s::text IS NULL OR c.jurisdiction_state = %(state)s) "
        "AND (%(on)s::date IS NULL OR (c.effective_from <= %(on)s AND (c.effective_to IS NULL OR c.effective_to >= %(on)s))) "
        "AND (%(tsq)s = '' OR c.search @@ to_tsquery('english', %(tsq)s)) "
        "ORDER BY c.regime, c.effective_from DESC, c.chunk_key, c.version DESC LIMIT %(limit)s OFFSET %(offset)s",
        {"hist": include_history, "regime": regime, "topic": topic,
         "state": (state if state is None or state.startswith("IN") else f"IN-{state.upper()}"),
         "on": on, "tsq": " | ".join(t for t in tokens if t.isalnum()), **page})
    total = rows[0]["total"] if rows else 0
    items = [{**citation(r), "id": r["id"], "is_current": r["is_current"], "keywords": r["keywords"]} for r in rows]
    return {"items": items, "total": total, "state": await corpus_state(tx)}


async def get_chunk(tx: Tx, chunk_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {_CHUNK_COLUMNS}, c.is_current FROM regulatory_chunks c {_ATTESTATION_JOIN} WHERE c.id = %(i)s",  # noqa: S608
        {"i": chunk_id})
    if row is None:
        raise NotFound("Corpus chunk not found.")
    attestations = await tx.fetch_all(
        "SELECT id, status, reviewer_name, icai_membership_no, note, chunk_version, attested_by, created_at "
        "FROM copilot_chunk_attestations WHERE org_id = app.current_org() AND chunk_key = %(k)s ORDER BY created_at DESC",
        {"k": row["chunk_key"]})
    return {**citation(row), "id": row["id"], "content": row["content"], "keywords": row["keywords"],
            "is_current": row["is_current"], "attestations": attestations}


async def attest(tx: Tx, p: Principal, chunk_id: uuid.UUID, body: AttestationIn) -> dict[str, Any]:
    chunk = await tx.fetch_one(
        "SELECT id, chunk_key, version, is_current, verification_status FROM regulatory_chunks WHERE id = %(i)s",
        {"i": chunk_id})
    if chunk is None:
        raise NotFound("Corpus chunk not found.")
    if not chunk["is_current"]:
        raise Invalid("This chunk has been superseded by a newer version; review the current one instead.",
                      code="chunk_superseded")
    row = await tx.fetch_one(
        "INSERT INTO copilot_chunk_attestations (org_id, chunk_id, chunk_key, chunk_version, status, reviewer_name, "
        " icai_membership_no, note, attested_by) VALUES (app.current_org(), %(c)s, %(k)s, %(v)s, %(s)s, %(r)s, %(m)s, "
        " %(n)s, %(u)s) RETURNING *",
        {"c": chunk["id"], "k": chunk["chunk_key"], "v": chunk["version"], "s": body.status,
         "r": body.reviewer_name.strip(), "m": body.icai_membership_no, "n": body.note, "u": p.user_id})
    assert row is not None
    await tx.audit("copilot.chunk_attested", "regulatory_chunk", chunk["id"],
                   {"chunk_key": chunk["chunk_key"], "version": chunk["version"], "status": body.status,
                    "reviewer_name": body.reviewer_name.strip(), "icai_membership_no": body.icai_membership_no})
    return row


async def list_notes(tx: Tx, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT id, title, content, topic, created_by, created_at, updated_at, count(*) OVER () AS total "
        "FROM copilot_notes WHERE org_id = app.current_org() ORDER BY updated_at DESC LIMIT %(limit)s OFFSET %(offset)s",
        clamp(limit, offset))
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


async def create_note(tx: Tx, p: Principal, body: NoteIn) -> dict[str, Any]:
    row = await tx.fetch_one(
        "INSERT INTO copilot_notes (org_id, title, content, topic, created_by) "
        "VALUES (app.current_org(), %(t)s, %(c)s, %(topic)s, %(u)s) "
        "RETURNING id, title, content, topic, created_by, created_at, updated_at",
        {"t": body.title.strip(), "c": body.content, "topic": body.topic, "u": p.user_id})
    assert row is not None
    await tx.audit("copilot.note_created", "copilot_note", row["id"], {"title": row["title"]})
    return row


async def delete_note(tx: Tx, note_id: uuid.UUID) -> None:
    deleted = await tx.execute("DELETE FROM copilot_notes WHERE org_id = app.current_org() AND id = %(i)s", {"i": note_id})
    if not deleted:
        raise NotFound("Note not found.")
    await tx.audit("copilot.note_deleted", "copilot_note", note_id, {})


async def reload(c: Container) -> dict[str, Any]:
    if not c.settings.owner_database_url:
        raise Unavailable("This server cannot reload the corpus. Run `python -m koshai.modules.copilot.corpus` "
                          "with the owner database URL during deployment.", code="corpus_loader_unavailable")
    return await ensure_loaded(c, force=True)


def main() -> None:  # pragma: no cover - deployment entry point
    """``python -m koshai.modules.copilot.corpus`` — load the seed corpus as the owner role."""
    import os
    import sys

    from koshai.ai.sarvam import SarvamGateway
    from koshai.ai.spend import cost_micro
    from koshai.ai.usage import collect_usage
    from koshai.config import get_settings, normalize_pg_url
    from koshai.core.container import build_container

    url = os.environ.get("KOSHAI_OWNER_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("KOSHAI_OWNER_DATABASE_URL (or DATABASE_URL) is not set")
    settings = get_settings()
    container = build_container(settings)
    owner_url = normalize_pg_url(url)
    with psycopg.connect(owner_url, autocommit=True) as conn, conn.transaction():
        conn.execute("SET LOCAL ROLE koshai_owner")
        row = conn.execute("SELECT fingerprint, embedding_provider FROM regulatory_corpus_state").fetchone()
    if row is not None and tuple(row) == (read_seeds()[1], container.ai.provider):
        print("regulatory corpus: up to date")  # embedding costs credits, so only when something changed
        return
    if container.ai.available:
        container.ai = SarvamGateway(settings)  # no API database here; the cost is written by the owner below
    with collect_usage() as used:
        embeddings, provider = asyncio.run(embed_seeds(container))
    changed = _load_as_owner(owner_url, embeddings, provider)
    with psycopg.connect(owner_url, autocommit=True) as conn, conn.transaction():
        conn.execute("SET LOCAL ROLE koshai_owner")
        for item in used:
            conn.execute("SELECT app.ai_spend_add(%s, %s, %s)", (item.capability, item.model, cost_micro(item)))
    print(f"regulatory corpus: {changed} chunk(s) written, embeddings by {provider}")


if __name__ == "__main__":  # pragma: no cover
    main()

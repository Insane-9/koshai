"""Personal CA Copilot: ``POST /copilot/ask``.

Pipeline (each step deterministic unless marked):

1. ``guard.screen`` refuses evasion, backdating, fabrication, certification/UDIN, other tenants'
   data and prompt injection before anything runs (the optional classifier can only add refusals).
2. Tools are picked from the allow-list in ``tools.TOOLS`` and run as read-only SQL → rows + figures.
   A caller without ``ledger.read`` gets no book figures.
3. The regulatory corpus is searched, filtered by date (so one tax year sees one Income-tax Act)
   and State; a cross-year question gets one labelled side per year.
   "When is ... due?" is answered from the due-date rules, never from memory.
4. A template answer is composed from the figures, due dates and chunks.
5. (model) With AI available, the model drafts an answer; ``verify.check`` extracts every amount,
   cited chunk and section number. Any amount not equal to a tool figure / tool row (or quoted in a
   retrieved chunk), any citation not retrieved, any section not in the retrieved chunks → the draft
   is discarded and the template answer is used.
6. Grounding badge, disclaimer and — when grounding is weak — a CA verification checklist.

KoshAI never issues statutory audit reports, certificates or UDINs (Chartered Accountants Act, 1949).
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date
from typing import Any

from pydantic import BaseModel, Field

from koshai.ai.gateway import AIError, ChatMessage, wrap_untrusted
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import NotFound
from koshai.core.money import format_inr
from koshai.modules.copilot import compliance, corpus, guard, tools, verify
from koshai.modules.copilot.common import (
    ADVISORY_NOTICE,
    DISCLAIMER,
    JS,
    entity_profile,
    fiscal_label,
    resolve_entity,
    today_ist,
)
from koshai.modules.ledger import reports

EXCERPT_CHARS = 320
MAX_CHECKLIST = 8

_LEGAL_HINT = re.compile(
    r"\b(?:tax|taxes|gst|tds|tcs|itc|rcm|lut|act|section|sections|rule|rules|law|laws|legal|labour|labor|code|codes|"
    r"pf|epf|esi|esic|gratuity|professional\s+tax|compan(?:y|ies)\s+act|roc|mca|llp|filing|file|return|returns|due|"
    r"deadline|deduct\w*|deduction|exempt\w*|fema|fdi|rbi|dpiit|startup|presumptive|audit|comply|compliance|"
    r"registration|register|threshold|limit|penalty|interest\s+on|notice|circular|notification|ind\s*as|"
    r"schedule\s+iii|allowed|allowable|disallow\w*|applies|applicable|duty|duties|stamp|cess|levy|levies|licen[cs]e|"
    r"permit|statut\w*|regulat\w*)\b", re.I)

_ABOUT_THE_PROMPT = re.compile(r"\b(?:FIGURES|PROVISIONS|DUE_DATES)\b|\b(?i:(?:provided|given|supplied|retrieved)\s+(?:text|texts|figures|provisions?|information|data|context|excerpts?|documents?))\b")

SYSTEM_PROMPT = (
    "You are KoshAI's Personal CA copilot for an Indian business. Answer ONLY from the FIGURES, DUE_DATES and "
    "PROVISIONS given. Start with the direct answer. The reader cannot see those headings, so never write them, and do not say what was or was not retrieved. "
    "Quote amounts exactly as written in FIGURES (to the paisa) or not at all; never compute, round or estimate a new "
    "amount. In the answer, call a provision by its title, never by its chunk_key; chunk_keys go only in citations. "
    "Never mention a section or rule number that is not in PROVISIONS. If they do not answer the question, say so. You do not audit, certify, issue UDINs or file returns. "
    "Reply as JSON: {\"answer\": string, \"citations\": [chunk_key, ...]}."
)
ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["answer", "citations"],
    "properties": {"answer": {"type": "string", "maxLength": 6000},
                   "citations": {"type": "array", "maxItems": 12, "items": {"type": "string", "maxLength": 120}}},
}


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    session_id: uuid.UUID | None = None
    as_of: date | None = None
    entity_id: uuid.UUID | None = None


# --- sessions ------------------------------------------------------------------------------------


async def _session(tx: Tx, p: Principal, body: AskIn) -> uuid.UUID:
    if body.session_id is None:
        row = await tx.fetch_one(
            "INSERT INTO copilot_sessions (org_id, user_id, title) VALUES (app.current_org(), %(u)s, %(t)s) RETURNING id",
            {"u": p.user_id, "t": " ".join(body.question.split())[:120]})
        assert row is not None
        return row["id"]  # type: ignore[no-any-return]
    touched = await tx.execute(
        "UPDATE copilot_sessions SET title = title WHERE org_id = app.current_org() AND id = %(i)s AND user_id = %(u)s",
        {"i": body.session_id, "u": p.user_id})
    if not touched:
        raise NotFound("Copilot session not found.")
    return body.session_id


async def list_sessions(tx: Tx, p: Principal) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT id, title, created_at, updated_at FROM copilot_sessions "
        "WHERE org_id = app.current_org() AND user_id = %(u)s ORDER BY updated_at DESC LIMIT 50", {"u": p.user_id})
    return {"items": rows, "total": len(rows)}


async def get_session(tx: Tx, p: Principal, session_id: uuid.UUID) -> dict[str, Any]:
    s = await tx.fetch_one(
        "SELECT * FROM copilot_sessions WHERE org_id = app.current_org() AND id = %(i)s AND user_id = %(u)s",
        {"i": session_id, "u": p.user_id})
    if s is None:
        raise NotFound("Copilot session not found.")
    msgs = await tx.fetch_all(
        "SELECT * FROM copilot_messages WHERE org_id = app.current_org() AND session_id = %(i)s ORDER BY created_at",
        {"i": session_id})
    return {**s, "messages": msgs}


# --- composition ---------------------------------------------------------------------------------


def _excerpt(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= EXCERPT_CHARS:
        return flat
    cut = flat[:EXCERPT_CHARS]
    stop = cut.rfind(". ")
    return (cut[: stop + 1] if stop > EXCERPT_CHARS // 2 else cut.rstrip() + "…")


def _public_citation(ch: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in ch.items() if k != "content"}


def grounding_of(chunks: list[dict[str, Any]], *, legal: bool, notes: list[dict[str, Any]], figures: int,
                 as_of: date) -> dict[str, Any]:
    if chunks:
        statuses = {ch["effective_status"] for ch in chunks}
        badge = "verified_corpus" if statuses <= {"verified", "attested"} else "unverified_or_stale"
    elif legal and notes:
        badge = "general_principle"
    else:
        badge = "no_grounding"
    scope = ("books_and_law" if figures and legal else "books" if figures else "law" if legal else "none")
    dates = sorted({ch["effective_from"] for ch in chunks})
    return {"badge": badge, "scope": scope, "as_of": as_of.isoformat(), "sql_figures": figures, "chunks": len(chunks),
            "effective_from": [d.isoformat() for d in dates], "workspace_notes": len(notes),
            "statuses": sorted({ch["effective_status"] for ch in chunks})}


def checklist(question: str, chunks: list[dict[str, Any]], grounding: dict[str, Any], *, comparison: bool,
              needs_judgement: bool) -> list[str]:
    weak = grounding["badge"] != "verified_corpus" and grounding["scope"] in ("law", "books_and_law")
    if not weak and not needs_judgement:
        return []
    items: list[str] = []
    for ch in chunks[:5]:
        items.append(f"Confirm {ch['act_or_rule']}, {ch['section_ref']} ({ch['title']}) is current, applies to your "
                     f"facts, and matches the official text — it is marked {ch['effective_status']}.")
    if not chunks:
        items.append(f"No provision on file answers this. Ask your CA directly: “{' '.join(question.split())[:200]}”.")
    if comparison:
        items.append("Confirm which Act governs each transaction by its tax year (Income-tax Act, 1961 up to FY 2025-26; "
                     "Income-tax Act, 2025 from 1 April 2026).")
    if needs_judgement:
        items.append("Conflicting rulings or circulars are on file — this needs professional judgement.")
    items.append("Check for later Finance Act amendments, notifications or circulars that change the position.")
    items.append("Keep the working papers (ledger extracts, invoices, challans) with your CA's conclusion.")
    return items[:MAX_CHECKLIST]


def template_answer(*, as_of: date, results: list[tools.ToolResult], chunks: list[dict[str, Any]],
                    query: corpus.LegalQuery, legal: bool, notes: list[dict[str, Any]], books_denied: bool,
                    needs_judgement: bool, dues: list[dict[str, Any]] | None = None) -> str:
    lines: list[str] = []
    for d in dues or []:
        when = f" Next: {d['next']}." if d["next"] else ""
        lines.append(f"{d['title']}: {d['rule']}.{when} [{d['source_ref']}; {d['status']}]")
    if books_denied:
        lines.append("Your role cannot see this workspace's books, so no figures are included.")
    for r in results:
        if r.unavailable:
            lines.append(f"{r.label}: not available — {r.unavailable}")
        else:
            lines += r.lines
    if chunks:
        if lines:
            lines.append("")
        sides: dict[str | None, list[dict[str, Any]]] = {}
        for ch in chunks:
            sides.setdefault(ch["side"], []).append(ch)
        for side, group in sides.items():
            lines.append(f"Under {side}:" if side else f"Provisions in force on {as_of:%d %b %Y}:")
            for ch in group:
                lines.append(f"• {ch['act_or_rule']}, {ch['section_ref']} — {ch['title']} "
                             f"[{ch['effective_status']}; {ch['regime_label']}]: {_excerpt(ch['content'])}")
        if query.comparison and len(sides) < len(query.sides):
            missing = [s.label for s in query.sides if s.label not in sides]
            lines.append(f"Nothing on file matched for: {', '.join(str(m) for m in missing)}.")
    elif legal and not dues:
        lines.append("I don't have a provision on file that answers this, so I won't guess. The checklist below "
                     "lists what to confirm with your CA.")
    if notes:
        lines.append("")
        lines.append("Your workspace notes (written by your team — not law):")
        lines += [f"• {n['title']}" for n in notes]
    if needs_judgement:
        lines.append("Note: conflicting rulings or circulars exist on this point — it needs professional judgement.")
    if not lines:
        lines.append("I couldn't match this to your books or to a provision on file. Try asking about cash, profit and "
                     "loss, the balance sheet, an account, ratios, receivables, payables, or a GST / TDS / labour / "
                     "company-law topic.")
    lines += ["", DISCLAIMER, ADVISORY_NOTICE]
    return "\n".join(lines)


def _figure_payload(figures: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [{"label": f["label"], "amount": format_inr(f["amount_minor"])} for f in figures]


def _provision_payload(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{"chunk_key": ch["chunk_key"], "act_or_rule": ch["act_or_rule"], "section_ref": ch["section_ref"],
             "title": ch["title"], "applies_to": ch["side"] or "today", "status": ch["effective_status"],
             "content": ch["content"]} for ch in chunks]


def without_keys(answer: str, chunks: list[dict[str, Any]]) -> str:
    """Internal labels mean nothing to a reader: name the provision instead."""
    for ch in sorted(chunks, key=lambda ch: -len(ch["chunk_key"])):
        answer = re.sub(rf"(?:\b(?:chunk|provision)\s+)?['\"`‘“]?{re.escape(ch['chunk_key'])}['\"`’”]?",
                        lambda _, title=ch["title"]: f"“{title}”", answer, flags=re.I)
    return answer


async def _generate(c: Container, question: str, *, figures: list[dict[str, Any]], rows: list[Any],
                    chunks: list[dict[str, Any]], dues: list[dict[str, Any]]) -> tuple[str | None, dict[str, Any]]:
    """(model) Draft an answer and verify it. Returns ``(text or None, verifier report)``."""
    prompt = (f"FIGURES (from SQL over this workspace's ledger):\n{json.dumps(_figure_payload(figures), ensure_ascii=False)}\n\n"
              + (f"DUE_DATES (rules on file):\n{json.dumps(dues, ensure_ascii=False)}\n\n" if dues else "")
              + f"PROVISIONS (retrieved from the regulatory corpus):\n"
              f"{json.dumps(_provision_payload(chunks), ensure_ascii=False, default=str)}\n\n"
              + wrap_untrusted("user question", question, limit=2000))
    try:
        res = await c.ai.chat([ChatMessage("system", SYSTEM_PROMPT), ChatMessage("user", prompt)],
                              json_schema=ANSWER_SCHEMA, max_tokens=900)
    except AIError as exc:
        return None, {"status": "model_unavailable", "error": exc.code or "ai_error"}
    parsed = res.parsed if isinstance(res.parsed, dict) else None
    answer = parsed.get("answer") if parsed else None
    cited = parsed.get("citations") if parsed else None
    if not isinstance(answer, str) or not answer.strip() or not isinstance(cited, list) \
            or not all(isinstance(k, str) for k in cited):
        return None, {"status": "rejected", "problems": [{"kind": "unparseable_model_output"}]}
    # Statutory amounts quoted verbatim in a retrieved chunk may be repeated; everything else must be a tool amount.
    corpus_amounts = [{"label": "corpus", "amount_minor": a["amount_minor"]}
                      for ch in chunks for a in verify.extract_amounts(ch["content"]) if a["amount_minor"] is not None]
    answer = without_keys(answer, chunks)
    if _ABOUT_THE_PROMPT.search(answer):       # talking about its own instructions instead of the books
        return None, {"status": "rejected", "problems": [{"kind": "talks_about_the_prompt"}]}
    given = [{"chunk_key": "", "title": d["title"], "content": f"{d['rule']} {d['source_ref']}"} for d in dues]
    problems = verify.check(answer, cited_keys=cited, figures=figures + corpus_amounts, rows=rows, chunks=chunks + given)
    if problems:
        return None, {"status": "rejected", "problems": problems[:20]}
    return answer.strip(), {"status": "accepted", "amounts_checked": len(verify.extract_amounts(answer)),
                            "citations_checked": len(cited), "sections_checked": len(verify.extract_sections(answer))}


# --- ask -----------------------------------------------------------------------------------------


async def _store(tx: Tx, session_id: uuid.UUID, question: str, out: dict[str, Any]) -> dict[str, Any]:
    await tx.execute(
        "INSERT INTO copilot_messages (org_id, session_id, role, content) VALUES (app.current_org(), %(s)s, 'user', %(c)s)",
        {"s": session_id, "c": question})
    msg = await tx.fetch_one(
        "INSERT INTO copilot_messages (org_id, session_id, role, content, citations, sql_facts, figures, tool_calls, "
        " ca_checklist, grounding, grounding_badge, generation, verifier, refused, refusal_category, grounding_verified, "
        " needs_professional_judgement, has_unverified_rules) "
        "VALUES (app.current_org(), %(s)s, 'assistant', %(content)s, %(citations)s, %(facts)s, %(figures)s, %(tools)s, "
        " %(checklist)s, %(grounding)s, %(badge)s, %(generation)s, %(verifier)s, %(refused)s, %(category)s, %(gv)s, "
        " %(npj)s, %(hur)s) RETURNING *",
        {"s": session_id, "content": out["answer"], "citations": JS(out["citations"]), "facts": JS(out["sql_facts"]),
         "figures": JS(out["figures"]), "tools": JS(out["tool_calls"]), "checklist": JS(out["ca_checklist"]),
         "grounding": JS(out["grounding_detail"]), "badge": out["grounding"], "generation": out["generation"],
         "verifier": JS(out["verifier"]), "refused": out["refused"],
         "category": out["refusal"]["category"] if out["refusal"] else None, "gv": out["grounding_verified"],
         "npj": out["needs_professional_judgement"], "hur": out["has_unverified_rules"]})
    assert msg is not None
    return msg


async def ask(c: Container, tx: Tx, p: Principal, body: AskIn) -> dict[str, Any]:
    as_of = body.as_of or today_ist()
    question = body.question.strip()
    session_id = await _session(tx, p, body)

    refusal = guard.screen(question) or await guard.classify(c.ai, question)
    if refusal is not None:
        out: dict[str, Any] = {
            "answer": refusal.text(f"{DISCLAIMER} {ADVISORY_NOTICE}"), "figures": [], "citations": [], "tool_calls": [],
            "sql_facts": {}, "grounding": "no_grounding",
            "grounding_detail": {"badge": "no_grounding", "scope": "none", "as_of": as_of.isoformat(), "sql_figures": 0,
                                 "chunks": 0},
            "disclaimer": f"{DISCLAIMER} {ADVISORY_NOTICE}", "ca_checklist": [], "generation": "refusal",
            "verifier": {"status": "not_run"}, "refused": True,
            "refusal": {"category": refusal.category, "title": refusal.title, "alternatives": list(refusal.alternatives),
                        "matched_by": refusal.matched_by},
            "grounding_verified": True, "needs_professional_judgement": False, "has_unverified_rules": False,
            "workspace_notes": []}
        msg = await _store(tx, session_id, question, out)
        await tx.audit("copilot.refused", "copilot_session", session_id,
                       {"category": refusal.category, "matched_by": refusal.matched_by})
        return {"session_id": session_id, "message": msg, **out}

    entity_id = await resolve_entity(tx, p, body.entity_id)
    entity = await entity_profile(tx, entity_id)
    await corpus.ensure_loaded(c)
    query = corpus.analyse(question, as_of=as_of, default_state=entity.get("state_code"))
    chunks = await corpus.retrieve(c, tx, query)
    notes = await corpus.search_notes(tx, query)
    dues = await compliance.deadlines(tx, question, state=entity.get("state_code"), on=as_of)

    wanted = await tools.select(tx, question)
    books_denied = bool(wanted) and not p.can("ledger.read")
    selections = [] if books_denied else wanted
    if selections and chunks and not _LEGAL_HINT.search(question) and not query.comparison:
        chunks = []  # "what is my cash balance?" is about the books; the cash-payment provision is noise
    fy_start = await reports.fiscal_year_start(tx, as_of)
    results = await tools.run(tools.ToolContext(tx=tx, p=p, as_of=as_of, fy_start=fy_start, entity_id=entity_id, question=question),
                              selections)
    figures = [f for r in results for f in r.figures]
    rows = [r.rows for r in results]
    legal = bool(chunks) or bool(_LEGAL_HINT.search(question))
    needs_judgement = any(ch["conflicting_rulings"] or ch["effective_status"] == "disputed" for ch in chunks)

    answer = template_answer(as_of=as_of, results=results, chunks=chunks, query=query, legal=legal, notes=notes,
                             books_denied=books_denied, needs_judgement=needs_judgement, dues=dues)
    generation, verifier = "template", {"status": "not_run", "reason": "ai_unavailable"}
    if c.ai.available and (figures or chunks or dues):
        draft, verifier = await _generate(c, question, figures=figures, rows=rows, chunks=chunks, dues=dues)
        if draft is not None:
            answer, generation = f"{draft}\n\n{DISCLAIMER}\n{ADVISORY_NOTICE}", "model"
        elif verifier["status"] == "rejected":
            generation = "template_after_rejection"

    grounding = grounding_of(chunks, legal=legal, notes=notes, figures=len(figures), as_of=as_of)
    citations = [_public_citation(ch) for ch in chunks]
    out = {
        "answer": answer, "figures": figures, "citations": citations,
        "tool_calls": [{**r.public(), "figures": len(r.figures)} for r in results],
        "sql_facts": {"as_of": as_of.isoformat(), "fiscal_year": fiscal_label(fy_start), "entity_id": entity_id,
                      "tools": [r.tool for r in results]},
        "grounding": grounding["badge"], "grounding_detail": grounding,
        "disclaimer": f"{DISCLAIMER} {ADVISORY_NOTICE}",
        "ca_checklist": checklist(question, chunks, grounding, comparison=query.comparison, needs_judgement=needs_judgement),
        "generation": generation, "verifier": verifier, "refused": False, "refusal": None,
        "grounding_verified": generation != "template_after_rejection",
        "needs_professional_judgement": needs_judgement,
        "has_unverified_rules": any(ch["effective_status"] not in ("verified", "attested") for ch in chunks)
        or any(d["status"] not in ("verified", "attested") for d in dues),
        "workspace_notes": [{"id": n["id"], "title": n["title"], "content": n["content"]} for n in notes],
        "comparison": query.comparison, "sides": [s.label for s in query.sides],
    }
    msg = await _store(tx, session_id, question, out)
    await tx.audit("copilot.asked", "copilot_session", session_id,
                   {"generation": generation, "grounding": grounding["badge"], "tools": [r.tool for r in results],
                    "chunks": [ch["chunk_key"] for ch in chunks]})
    return {"session_id": session_id, "message": msg, **out}

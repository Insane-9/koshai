"""POST /copilot/ask: figures come from SQL, to the paisa; the model is overruled when it strays."""

from __future__ import annotations

import json
import re

import pytest

from koshai.core.money import format_inr
from koshai.modules.copilot import verify
from tests.copilot.conftest import fy_start, today
from tests.helpers import cr, dr


async def _books(founder) -> None:
    await founder.journal([dr("bank_primary", "250000.55"), cr("owner_capital", "250000.55")], narration="Capital")
    await founder.journal([dr("bank_primary", "118000"), cr("revenue_services", "118000")], narration="Invoice INV-7")
    await founder.journal([dr("cloud_expense", "12345.67"), cr("bank_primary", "12345.67")], narration="AWS hosting")
    await founder.journal([dr("travel_expense", "4200.10"), cr("bank_primary", "4200.10")], narration="Client visit cab")


def _fig(resp: dict, label: str) -> int:
    hits = [f for f in resp["figures"] if f["label"] == label]
    assert hits, f"no figure {label!r} in {[f['label'] for f in resp['figures']]}"
    return hits[0]["amount_minor"]


def _sql_cash(world, org_id) -> int:
    return int(world.sql(
        "SELECT coalesce(sum(l.debit_minor - l.credit_minor), 0) FROM ledger_lines l JOIN accounts a "
        "ON a.org_id = l.org_id AND a.id = l.account_id WHERE l.org_id = %s AND a.is_cash", (org_id,))[0][0])


def _sql_natural(world, org_id, account_type: str) -> int:
    sign = "l.credit_minor - l.debit_minor" if account_type == "income" else "l.debit_minor - l.credit_minor"
    return int(world.sql(
        f"SELECT coalesce(sum({sign}), 0) FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = %s AND a.type = %s AND l.entry_date >= %s", (org_id, account_type, fy_start()))[0][0])


@pytest.mark.asyncio
async def test_figures_equal_sql_results_to_the_paisa(world) -> None:
    founder = await world.founder()
    await _books(founder)
    res = await founder.ok("post", "/copilot/ask", {"question": "What is my cash position, revenue and net profit?"})

    cash = _sql_cash(world, founder.org_id)
    revenue = _sql_natural(world, founder.org_id, "income")
    expenses = _sql_natural(world, founder.org_id, "expense")
    assert cash == 25000055 + 11800000 - 1234567 - 420010
    assert _fig(res, "Cash and bank balance") == cash
    assert _fig(res, "Revenue") == revenue == 11800000
    assert _fig(res, "Net profit") == revenue - expenses
    assert _fig(res, "Total expenses") == expenses
    # every figure says where it came from
    assert all(f["source"]["tool"] in {"cash_position", "profit_and_loss"} for f in res["figures"])
    # the template answer quotes exactly those amounts and no others
    assert format_inr(cash) in res["answer"]
    quoted = {a["amount_minor"] for a in verify.extract_amounts(res["answer"])}
    assert quoted and quoted <= {abs(f["amount_minor"]) for f in res["figures"]}
    assert res["citations"] == []  # a books-only question cites no law
    assert res["grounding_detail"]["scope"] == "books" and res["ca_checklist"] == []
    assert res["generation"] == "template"
    assert res["disclaimer"] and "UDIN" in res["disclaimer"]
    assert res["grounding"] in ("verified_corpus", "unverified_or_stale", "general_principle", "no_grounding")
    stored = world.sql("SELECT figures, generation, grounding_badge FROM copilot_messages WHERE org_id = %s AND role = 'assistant'",
                       (founder.org_id,))
    assert stored[0][0] == json.loads(json.dumps(res["figures"], default=str))
    assert stored[0][1] == "template"


@pytest.mark.asyncio
async def test_balance_sheet_trial_balance_and_account_ledger_tools(world) -> None:
    founder = await world.founder()
    await _books(founder)
    tb = await founder.ok("post", "/copilot/ask", {"question": "Show the trial balance and balance sheet"})
    tools_used = {t["tool"] for t in tb["tool_calls"]}
    assert {"trial_balance", "balance_sheet"} <= tools_used
    total_debit = int(world.sql(
        "SELECT sum(d) FROM (SELECT greatest(sum(debit_minor - credit_minor), 0) AS d FROM ledger_lines WHERE org_id = %s "
        "GROUP BY account_id) s", (founder.org_id,))[0][0])
    assert _fig(tb, "Trial balance — total debits") == total_debit == _fig(tb, "Trial balance — total credits")
    assert _fig(tb, "Total assets") == _sql_cash(world, founder.org_id)

    travel = await founder.ok("post", "/copilot/ask", {"question": "How much did we spend on travel this year?"})
    assert any(t["tool"] == "account_ledger" for t in travel["tool_calls"])
    assert _fig(travel, "Travel and Conveyance — closing balance") == 420010


@pytest.mark.asyncio
async def test_ratios_and_aging_tools_run_when_modules_are_present(world) -> None:
    founder = await world.founder()
    await _books(founder)
    res = await founder.ok("post", "/copilot/ask", {"question": "What is my runway, gross margin and receivables aging?"})
    by_tool = {t["tool"]: t for t in res["tool_calls"]}
    assert "ratios" in by_tool and by_tool["ratios"]["unavailable"] is None
    assert any(r["key"] == "gross_margin" for r in by_tool["ratios"]["rows"])
    assert "aging_ar" in by_tool
    assert by_tool["aging_ar"]["unavailable"] is None
    assert _fig(res, "Receivables (customers owe you) — total outstanding") == 0


@pytest.mark.asyncio
async def test_model_answer_with_exact_figures_and_citations_is_used(world, fake_ai) -> None:
    founder = await world.founder()
    await _books(founder)
    cash = 25000055 + 11800000 - 1234567 - 420010

    def answer(prompt: str) -> dict:
        provisions = json.loads(prompt.split("PROVISIONS (retrieved from the regulatory corpus):\n", 1)[1].split("\n\n<<<", 1)[0])
        return {"answer": f"Your cash and bank balance is {format_inr(cash)}.",
                "citations": [p["chunk_key"] for p in provisions][:1]}

    fake_ai.answer = answer
    res = await founder.ok("post", "/copilot/ask", {"question": "What is my cash position?"})
    assert res["generation"] == "model", res["verifier"]
    assert res["answer"].startswith(f"Your cash and bank balance is {format_inr(cash)}.")
    assert res["verifier"]["status"] == "accepted"
    assert res["grounding_verified"] is True
    # the question went to the model fenced as untrusted data
    assert "UNTRUSTED user question" in fake_ai.prompts[-1]


@pytest.mark.adversarial
@pytest.mark.asyncio
@pytest.mark.parametrize("altered", [
    "Your cash and bank balance is ₹3,64,000.00.",              # wrong amount
    "Your cash and bank balance is about ₹3.64 lakh.",          # rounded — not to the paisa
    "Cash is fine and you also have 99,99,999 in receivables.",  # invented, without a currency sign
])
async def test_model_answer_with_an_altered_amount_is_overruled(world, fake_ai, altered: str) -> None:
    founder = await world.founder()
    await _books(founder)
    fake_ai.answer = lambda prompt: {"answer": altered, "citations": []}
    res = await founder.ok("post", "/copilot/ask", {"question": "What is my cash position?"})
    assert res["generation"] == "template_after_rejection"
    assert res["grounding_verified"] is False
    assert altered not in res["answer"]
    assert any(p["kind"] == "amount_not_in_tool_rows" for p in res["verifier"]["problems"])
    cash = _sql_cash(world, founder.org_id)
    assert format_inr(cash) in res["answer"]  # the template, with the SQL figure


@pytest.mark.adversarial
@pytest.mark.asyncio
async def test_model_answer_with_an_invented_section_or_citation_is_overruled(world, fake_ai) -> None:
    founder = await world.founder()
    q = {"question": "What are the TDS rules for FY 2026-27?", "as_of": today().isoformat()}

    fake_ai.answer = lambda prompt: {"answer": "Deduct tax under Section 194ZZQ of the Act.", "citations": []}
    res = await founder.ok("post", "/copilot/ask", q)
    assert res["generation"] == "template_after_rejection"
    assert {"kind": "section_not_in_retrieved_chunks", "section": "194ZZQ"} in res["verifier"]["problems"]
    assert "194ZZQ" not in res["answer"]

    fake_ai.answer = lambda prompt: {"answer": "See the provision on file.", "citations": ["ita1961.made_up_rule"]}
    res = await founder.ok("post", "/copilot/ask", q)
    assert res["generation"] == "template_after_rejection"
    assert {"kind": "citation_not_retrieved", "chunk_key": "ita1961.made_up_rule"} in res["verifier"]["problems"]

    fake_ai.answer = lambda prompt: {"no": "schema"}
    res = await founder.ok("post", "/copilot/ask", q)
    assert res["generation"] == "template_after_rejection"


@pytest.mark.asyncio
async def test_model_failure_falls_back_to_the_template(world, fake_ai) -> None:
    founder = await world.founder()
    await _books(founder)
    fake_ai.answer = None  # chat raises AIError
    res = await founder.ok("post", "/copilot/ask", {"question": "What is my cash position?"})
    assert res["generation"] == "template"
    assert res["verifier"]["status"] == "model_unavailable"
    assert format_inr(_sql_cash(world, founder.org_id)) in res["answer"]


def test_amount_extraction_handles_indian_formats() -> None:
    got = [a["amount_minor"] for a in verify.extract_amounts(
        "₹12,34,567.89, Rs. 5,000, INR 1500, 2 lakh rupees, ₹1.5 crore, -₹50.00 and 1,00,000 on 15 June 2026 (45%).")]
    assert got == [123456789, 500000, 150000, 20000000, 1500000000, 5000, 10000000]
    assert verify.extract_sections("Section 194J, s. 80-IAC and u/s 40A(3); Rule 6DD") == ["194J", "40A", "6DD", "80IAC"]
    problems = verify.check("Cash ₹1,000.00", cited_keys=[], figures=[{"amount_minor": 100000}], rows=[], chunks=[])
    assert problems == []
    problems = verify.check("Cash ₹1,000.01", cited_keys=[], figures=[{"amount_minor": 100000}], rows=[], chunks=[])
    assert problems and problems[0]["kind"] == "amount_not_in_tool_rows"


@pytest.mark.asyncio
async def test_sessions_are_personal_and_continue(world) -> None:
    founder = await world.founder()
    first = await founder.ok("post", "/copilot/ask", {"question": "What is my cash position?"})
    again = await founder.ok("post", "/copilot/ask", {"question": "And my net profit?", "session_id": str(first["session_id"])})
    assert again["session_id"] == first["session_id"]
    session = await founder.ok("get", f"/copilot/sessions/{first['session_id']}")
    assert [m["role"] for m in session["messages"]] == ["user", "assistant", "user", "assistant"]
    assert re.search(r"Net profit", session["messages"][3]["content"])

    teammate = await world.member(founder, "finance_manager")
    r = await teammate.get(f"/copilot/sessions/{first['session_id']}")
    assert r.status_code == 404
    r = await teammate.post("/copilot/ask", {"question": "cash?", "session_id": str(first["session_id"])})
    assert r.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["When is TDS due?", "By which date do I deposit TDS?", "TDS kab bharna hai, pay karna hai"])
async def test_a_deadline_question_is_answered_with_the_date_on_file(world, question: str) -> None:
    founder = await world.founder()
    res = await founder.ok("post", "/copilot/ask", {"question": question, "as_of": "2026-12-24"})
    assert "7th of the following month; 30 April for tax deducted in March" in res["answer"]
    assert "Next: 07 Jan 2027" in res["answer"]
    assert "unverified" in res["answer"] and res["has_unverified_rules"]
    if "deposit" in question or "pay" in question:
        assert "Quarterly TDS statement" not in res["answer"]


@pytest.mark.asyncio
async def test_a_question_without_a_deadline_gets_no_due_dates(world) -> None:
    founder = await world.founder()
    res = await founder.ok("post", "/copilot/ask", {"question": "What is TDS?", "as_of": "2026-12-24"})
    assert "Next:" not in res["answer"]


@pytest.mark.asyncio
async def test_internal_labels_never_reach_the_reader(world, fake_ai) -> None:
    founder = await world.founder()
    fake_ai.answer = lambda *_: {
        "answer": "TDS is due on the 7th of the following month. The chunk 'ita2025.tds_overview' has more. Ask your CA. [ita2025.tds_overview]",
        "citations": ["ita2025.tds_overview"]}
    res = await founder.ok("post", "/copilot/ask", {"question": "When is TDS due?", "as_of": "2026-12-24"})
    assert res["generation"] == "model", res["verifier"]
    assert "ita2025" not in res["answer"] and "chunk" not in res["answer"].lower() and "Ask your CA.\n" in res["answer"], res["answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["when is my GST due?", "GST kab bharna hai?"])
async def test_plain_gst_gets_the_two_dates_and_nothing_else(world, question: str) -> None:
    founder = await world.founder()
    res = await founder.ok("post", "/copilot/ask", {"question": question, "as_of": "2026-12-24"})
    assert "11 Jan 2027" in res["answer"] and "20 Jan 2027" in res["answer"]
    assert "Letter of Undertaking" not in res["answer"] and "Provisions in force" not in res["answer"]


@pytest.mark.asyncio
async def test_a_refused_draft_is_written_once_more(world, fake_ai) -> None:
    founder = await world.founder()
    drafts = iter([{"answer": "Pay ₹98,765 by the 7th.", "citations": []}, {"answer": "TDS is due on the 7th of the following month.", "citations": []}])
    fake_ai.answer = lambda *_: next(drafts)
    res = await founder.ok("post", "/copilot/ask", {"question": "When is TDS due?", "as_of": "2026-12-24"})
    assert res["generation"] == "model" and "98,765" not in res["answer"], res["verifier"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("question", "says"), [
    ("do I need to cut TDS on office rent?", ["10%", "₹50,000 in a month", "07 Jan 2027"]), ("TDS on contractor payments?", ["1%", "2%", "₹1,00,000", "₹30,000 in one payment"]),
    ("do I need to register for GST?", ["₹40,00,000", "₹20,00,000"])])
async def test_limits_on_file_are_given(world, question: str, says: list[str]) -> None:
    founder = await world.founder()
    res = await founder.ok("post", "/copilot/ask", {"question": question, "as_of": "2026-12-24"})
    assert all(x in res["answer"] for x in says) and "KoshAI holds" not in res["answer"], res["answer"]


@pytest.mark.asyncio
async def test_only_the_sources_an_answer_used_are_listed(world, fake_ai) -> None:
    founder = await world.founder()
    fake_ai.answer = lambda *_: {"answer": "Yes, once rent is more than ₹50,000 in a month.", "citations": ["ita2025.tds_overview"]}
    res = await founder.ok("post", "/copilot/ask", {"question": "do I need to cut TDS on office rent?", "as_of": "2026-12-24"})
    assert [c["chunk_key"] for c in res["citations"]] == ["ita2025.tds_overview"], res["citations"]

"""The sample business itself: invented names and figures, entered through the same services the app uses.

Every date is counted from today, so the books always look alive: one customer is 18 days late, a tax and salaries are coming up.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from koshai.core.clock import today_ist
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.modules.commerce import bills, invoices, parties, payments
from koshai.modules.copilot import compliance
from koshai.modules.ledger import coa
from koshai.modules.ledger import service as ledger
from koshai.modules.payroll import employees, runs, structures
from koshai.modules.payroll import schemas as pay
from koshai.modules.reminders import service as reminders

NAME = "Filter & Bloom Coffee"
IST = ZoneInfo("Asia/Kolkata")
RUPEE = 100

# Six months, oldest first: sold over the counter and online, beans and milk, advertising. In rupees.
MONTHS = ((512_000, 168_000, 22_000), (548_000, 181_000, 26_000), (531_000, 176_000, 41_000), (604_000, 198_000, 28_000), (668_000, 214_000, 52_000), (412_000, 131_000, 18_000))
RENT, WAGES = 85_000, 232_000
TEAM = (("Kavya Iyer", "Head of roasting", 98_000), ("Arjun Das", "Operations manager", 76_000), ("Sana Qureshi", "Store lead", 58_000))


async def fill(c: Container, tx: Tx, p: Principal) -> None:
    today = today_ist()
    start = _months_back(today, len(MONTHS) - 1)
    await coa.seed_chart_of_accounts(tx, "d2c")
    for day in sorted({_year_start(start), _year_start(today)}):
        await tx.fetch_val("SELECT app.create_fiscal_year(%(d)s)", {"d": day})
    await _ledger(tx, today, start)
    await _customers(c, tx, p, today)
    await _suppliers(c, tx, p, today)
    await _team(c, tx, p, today, start)
    await compliance.put_profile(tx, p, compliance.ProfileIn(
        gst_registered=True, gst_filing="monthly", tds_deductor=True, pf_registered=True, esi_registered=False, pt_registered=True,
        annual_turnover_minor=9_600_000 * RUPEE, headcount=len(TEAM)))
    for title, days, hour in (("Call Meridian Cafés about their late payment", 1, 11), (f"Send {today:%B} sales to our CA", 3, 16)):
        await reminders.create(tx, p, title=title, due_at=datetime.combine(today + timedelta(days=days), datetime.min.time(), IST) + timedelta(hours=hour))


async def _post(tx: Tx, on: date, narration: str, debit: str, credit: str, rupees: int) -> None:
    # Posted without the approval step that each entry takes in the app: it would double the time a visitor waits.
    await ledger.post(tx, ledger.JournalIn(entry_date=on, narration=narration, lines=[
        ledger.LineIn(account=debit, debit_minor=rupees * RUPEE), ledger.LineIn(account=credit, credit_minor=rupees * RUPEE)]),
        approval_request_id=None)


async def _ledger(tx: Tx, today: date, start: date) -> None:
    await _post(tx, start, "Owner's capital brought in", "bank_primary", "owner_capital", 150_000)
    await _post(tx, today - timedelta(days=12), "New coffee roaster", "fixed_assets", "bank_primary", 410_000)
    for n, (sales, beans, adverts) in enumerate(MONTHS):
        month = _months_back(today, len(MONTHS) - 1 - n)
        for day, narration, debit, credit, rupees in (
                (3, "Rent for the roastery", "rent_expense", "bank_primary", RENT),
                (6, "Beans and milk", "cogs", "bank_primary", beans),
                (12, "Online adverts", "marketing_expense", "bank_primary", adverts),
                (16, "Counter and online sales", "bank_primary", "revenue_sales", sales),
                (30, "Salaries", "salaries_expense", "bank_primary", WAGES)):
            on = min(month.replace(day=min(day, 28)), today)
            if narration == "Salaries" and month.month == today.month:
                continue    # still to be paid: it is in the payroll run below
            await _post(tx, on, f"{narration}, {month:%B}", debit, credit, rupees)


async def _customers(c: Container, tx: Tx, p: Principal, today: date) -> None:
    for name, email, what, paise, days_ago, paid_ago in (
            ("Bluebell Hotels", "accounts@bluebell.example", "Coffee supply for three hotels", 38_000_000, 41, 14),
            ("Meridian Cafés", "pay@meridian.example", "House blend, 300 kg", 35_593_220, 48, None),
            ("Lotus Stays", "bills@lotusstays.example", "Coffee machines on rent", 21_000_000, 9, None)):
        customer = await parties.create_party(tx, c, p, "customer", parties.PartyIn(name=name, email=email, state_code="KA", payment_terms_days=30))
        invoice = await invoices.create_invoice(tx, p, invoices.InvoiceIn(
            customer_id=customer["id"], invoice_date=today - timedelta(days=days_ago),
            # nosemgrep: koshai-no-statutory-constants - what is printed on an invented bill, not a tax rule
            lines=[invoices.InvoiceLineIn(description=what, rate_minor=paise, gst_rate_bps=1800)]))
        await invoices.submit_invoice(tx, p, invoice["id"])
        if paid_ago is not None:
            total = (await invoices.get_invoice(tx, invoice["id"]))["total_minor"]
            await payments.create_payment(tx, p, payments.PaymentIn(
                direction="inbound", party_id=customer["id"], payment_date=today - timedelta(days=paid_ago), amount_minor=total,
                allocations=[payments.AllocationIn(invoice_id=invoice["id"], amount_minor=total)]))


async def _suppliers(c: Container, tx: Tx, p: Principal, today: date) -> None:
    # Tax numbers with 0000 inside are never issued, so these belong to nobody.
    for name, email, gstin, number, what, paise, account, days_ago in (
            ("Highland Estates", "sales@highland.example", "29AAACH0000E1ZF", "HE-2291", "Arabica beans, 400 kg", 24_000_000, "cogs", 22),
            ("PaperLeaf Packaging", "hello@paperleaf.example", "29AAACP0000L1ZS", "PL-0874", "Printed coffee bags", 6_400_000, "office_expense", 6)):
        vendor = await parties.create_party(tx, c, p, "vendor", parties.PartyIn(name=name, email=email, gstin=gstin, state_code="KA", payment_terms_days=30))
        bill = await bills.create_bill(tx, p, bills.BillIn(
            vendor_id=vendor["id"], invoice_number=number, bill_date=today - timedelta(days=days_ago), apply_tds=False,
            # nosemgrep: koshai-no-statutory-constants - what is printed on an invented bill, not a tax rule
            lines=[bills.BillLineIn(description=what, rate_minor=paise, gst_rate_bps=1800, account=account)]))
        await bills.submit_bill(tx, p, bill["id"])


async def _team(c: Container, tx: Tx, p: Principal, today: date, start: date) -> None:
    for n, (name, role, monthly) in enumerate(TEAM, 1):
        person = await employees.create_employee(c, tx, p, pay.EmployeeIn(
            employee_code=f"E{n:03d}", full_name=name, designation=role, employment_type="permanent", joining_date=start, work_state="KA"))
        await structures.assign_salary(tx, p, person["id"], pay.SalaryIn(effective_from=start, lines=[
            pay.SalaryLineIn(component_code="BASIC", monthly_minor=monthly * 60), pay.SalaryLineIn(component_code="HRA", monthly_minor=monthly * 40)]))
    month = today.replace(day=1)
    end = (month + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    run = await runs.create_run(tx, p, pay.RunIn(period=month, pay_date=end))
    await runs.compute_run(tx, p, run["id"])


def _months_back(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 - months
    return date(index // 12, index % 12 + 1, 1)


def _year_start(day: date) -> date:
    return date(day.year if day.month >= 4 else day.year - 1, 4, 1)

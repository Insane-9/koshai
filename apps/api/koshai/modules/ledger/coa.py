"""Chart-of-accounts templates.

One sensible Indian base chart plus industry add-ons. Every account an automated posting
needs carries a ``system_key`` — modules look accounts up by key, never by code or name,
so founders can rename and renumber freely.

Tuple: (code, name, type, subtype, system_key, is_cash, cash_flow_category, schedule_iii_head, is_contra)
"""

from __future__ import annotations

from typing import Any

from koshai.core.db import Tx

A, L, E, I, X = "asset", "liability", "equity", "income", "expense"  # noqa: E741
OP, INV, FIN = "operating", "investing", "financing"

Row = tuple[str, str, str, str, str | None, bool, str, str, bool]

BASE: list[Row] = [
    # --- Assets ---------------------------------------------------------------------------
    ("1000", "Cash on Hand", A, "cash", "cash_on_hand", True, OP, "Cash and cash equivalents", False),
    ("1010", "Primary Bank Account", A, "bank", "bank_primary", True, OP, "Cash and cash equivalents", False),
    ("1020", "Payment Gateway Clearing", A, "other_current_asset", "gateway_clearing", False, OP, "Other current assets", False),
    ("1100", "Accounts Receivable", A, "receivable", "accounts_receivable", False, OP, "Trade receivables", False),
    ("1110", "Unbilled Revenue", A, "other_current_asset", "unbilled_revenue", False, OP, "Other current assets", False),
    ("1200", "TDS Receivable", A, "tax_asset", "tds_receivable", False, OP, "Current tax assets (net)", False),
    ("1210", "GST Input Credit - CGST", A, "tax_asset", "gst_input_cgst", False, OP, "Other current assets", False),
    ("1211", "GST Input Credit - SGST", A, "tax_asset", "gst_input_sgst", False, OP, "Other current assets", False),
    ("1212", "GST Input Credit - IGST", A, "tax_asset", "gst_input_igst", False, OP, "Other current assets", False),
    ("1300", "Prepaid Expenses", A, "prepaid", "prepaid_expenses", False, OP, "Other current assets", False),
    ("1310", "Employee Advances", A, "advance", "employee_advances", False, OP, "Short-term loans and advances", False),
    ("1320", "Vendor Advances", A, "advance", "vendor_advances", False, OP, "Short-term loans and advances", False),
    ("1330", "Security Deposits", A, "deposit", "security_deposits", False, INV, "Long-term loans and advances", False),
    ("1400", "Inventory", A, "inventory", "inventory", False, OP, "Inventories", False),
    ("1500", "Fixed Assets", A, "fixed_asset", "fixed_assets", False, INV, "Property, plant and equipment", False),
    ("1510", "Accumulated Depreciation", A, "fixed_asset", "accumulated_depreciation", False, OP, "Property, plant and equipment", True),
    ("1520", "Intangible Assets", A, "intangible", "intangible_assets", False, INV, "Intangible assets", False),
    ("1900", "Suspense - Unassigned", A, "suspense", "suspense", False, OP, "Other current assets", False),
    # --- Liabilities ----------------------------------------------------------------------
    ("2000", "Accounts Payable", L, "payable", "accounts_payable", False, OP, "Trade payables", False),
    ("2010", "Credit Card Payable", L, "card", "credit_card_payable", False, OP, "Other current liabilities", False),
    ("2100", "GST Output - CGST", L, "tax_payable", "gst_output_cgst", False, OP, "Other current liabilities", False),
    ("2101", "GST Output - SGST", L, "tax_payable", "gst_output_sgst", False, OP, "Other current liabilities", False),
    ("2102", "GST Output - IGST", L, "tax_payable", "gst_output_igst", False, OP, "Other current liabilities", False),
    ("2110", "GST Payable - Reverse Charge", L, "tax_payable", "gst_rcm_payable", False, OP, "Other current liabilities", False),
    ("2200", "TDS Payable", L, "tax_payable", "tds_payable", False, OP, "Other current liabilities", False),
    ("2201", "TDS on Salary Payable", L, "tax_payable", "tds_salary_payable", False, OP, "Other current liabilities", False),
    ("2210", "Provident Fund Payable", L, "statutory_payable", "pf_payable", False, OP, "Other current liabilities", False),
    ("2211", "ESI Payable", L, "statutory_payable", "esi_payable", False, OP, "Other current liabilities", False),
    ("2212", "Professional Tax Payable", L, "statutory_payable", "pt_payable", False, OP, "Other current liabilities", False),
    ("2213", "Labour Welfare Fund Payable", L, "statutory_payable", "lwf_payable", False, OP, "Other current liabilities", False),
    ("2300", "Salaries Payable", L, "payroll_payable", "salaries_payable", False, OP, "Other current liabilities", False),
    ("2310", "Employee Reimbursements Payable", L, "payroll_payable", "reimbursements_payable", False, OP, "Other current liabilities", False),
    ("2320", "Provision for Gratuity", L, "provision_long", "gratuity_provision", False, OP, "Long-term provisions", False),
    ("2400", "Customer Advances", L, "customer_advance", "customer_advances", False, OP, "Other current liabilities", False),
    ("2410", "Deferred Revenue", L, "deferred_revenue", "deferred_revenue", False, OP, "Other current liabilities", False),
    ("2500", "Accrued Expenses", L, "accrual", "accrued_expenses", False, OP, "Other current liabilities", False),
    ("2600", "Loans from Directors / Founders", L, "director_loan", "director_loan", False, FIN, "Long-term borrowings", False),
    ("2610", "Loans Payable", L, "loan_long", "loans_payable", False, FIN, "Long-term borrowings", False),
    # --- Equity ---------------------------------------------------------------------------
    ("3000", "Share Capital / Owner's Capital", E, "capital", "owner_capital", False, FIN, "Share capital", False),
    ("3010", "Securities Premium", E, "reserves", "securities_premium", False, FIN, "Reserves and surplus", False),
    ("3100", "Retained Earnings", E, "retained_earnings", "retained_earnings", False, OP, "Reserves and surplus", False),
    ("3200", "Owner Drawings", E, "drawings", "owner_drawings", False, FIN, "Reserves and surplus", True),
    # --- Income ---------------------------------------------------------------------------
    ("4000", "Sales Revenue", I, "revenue", "revenue_sales", False, OP, "Revenue from operations", False),
    ("4010", "Service Revenue", I, "revenue", "revenue_services", False, OP, "Revenue from operations", False),
    ("4100", "Other Income", I, "other_income", "other_income", False, OP, "Other income", False),
    ("4110", "Interest Income", I, "other_income", "interest_income", False, INV, "Other income", False),
    ("4120", "Foreign Exchange Gain - Realised", I, "other_income", "fx_gain_realized", False, OP, "Other income", False),
    ("4121", "Foreign Exchange Gain - Unrealised", I, "other_income", "fx_gain_unrealized", False, OP, "Other income", False),
    ("4130", "Discounts Received", I, "other_income", "discount_received", False, OP, "Other income", False),
    # --- Cost of revenue ------------------------------------------------------------------
    ("5000", "Cost of Goods Sold", X, "cogs", "cogs", False, OP, "Cost of materials consumed", False),
    ("5010", "Direct Costs", X, "cogs", "direct_costs", False, OP, "Other expenses", False),
    # --- Operating expenses ---------------------------------------------------------------
    ("6000", "Salaries and Wages", X, "payroll", "salaries_expense", False, OP, "Employee benefits expense", False),
    ("6010", "Employer PF Contribution", X, "payroll", "employer_pf_expense", False, OP, "Employee benefits expense", False),
    ("6011", "Employer ESI Contribution", X, "payroll", "employer_esi_expense", False, OP, "Employee benefits expense", False),
    ("6012", "Gratuity Expense", X, "payroll", "gratuity_expense", False, OP, "Employee benefits expense", False),
    ("6013", "Employer LWF Contribution", X, "payroll", "employer_lwf_expense", False, OP, "Employee benefits expense", False),
    ("6020", "Reimbursement Expense", X, "opex", "reimbursement_expense", False, OP, "Other expenses", False),
    ("6030", "Staff Welfare", X, "payroll", "staff_welfare", False, OP, "Employee benefits expense", False),
    ("6100", "Rent", X, "opex", "rent_expense", False, OP, "Other expenses", False),
    ("6110", "Software and Subscriptions", X, "opex", "software_expense", False, OP, "Other expenses", False),
    ("6120", "Cloud and Hosting", X, "opex", "cloud_expense", False, OP, "Other expenses", False),
    ("6130", "Legal and Professional Fees", X, "opex", "professional_fees", False, OP, "Other expenses", False),
    ("6140", "Marketing and Advertising", X, "opex", "marketing_expense", False, OP, "Other expenses", False),
    ("6150", "Travel and Conveyance", X, "opex", "travel_expense", False, OP, "Other expenses", False),
    ("6160", "Meals and Entertainment", X, "opex", "meals_expense", False, OP, "Other expenses", False),
    ("6170", "Office Expenses", X, "opex", "office_expense", False, OP, "Other expenses", False),
    ("6180", "Utilities and Internet", X, "opex", "utilities_expense", False, OP, "Other expenses", False),
    ("6190", "Telephone", X, "opex", "telephone_expense", False, OP, "Other expenses", False),
    ("6200", "Bank Charges", X, "opex", "bank_charges", False, OP, "Finance costs", False),
    ("6210", "Payment Gateway Fees", X, "opex", "gateway_fees", False, OP, "Other expenses", False),
    ("6220", "Interest Expense", X, "interest", "interest_expense", False, FIN, "Finance costs", False),
    ("6230", "Depreciation", X, "depreciation", "depreciation_expense", False, OP, "Depreciation and amortisation expense", False),
    ("6240", "Insurance", X, "opex", "insurance_expense", False, OP, "Other expenses", False),
    ("6250", "Repairs and Maintenance", X, "opex", "repairs_expense", False, OP, "Other expenses", False),
    ("6260", "Rates and Taxes", X, "opex", "rates_taxes", False, OP, "Other expenses", False),
    ("6300", "Foreign Exchange Loss - Realised", X, "fx", "fx_loss_realized", False, OP, "Other expenses", False),
    ("6301", "Foreign Exchange Loss - Unrealised", X, "fx", "fx_loss_unrealized", False, OP, "Other expenses", False),
    ("6310", "Bad Debts", X, "other_expense", "bad_debts", False, OP, "Other expenses", False),
    ("6320", "Rounding Off", X, "other_expense", "rounding_off", False, OP, "Other expenses", False),
    ("6900", "Miscellaneous Expenses", X, "other_expense", "misc_expense", False, OP, "Other expenses", False),
]

EXTRAS: dict[str, list[Row]] = {
    "saas": [
        ("4020", "Subscription Revenue", I, "revenue", "revenue_subscriptions", False, OP, "Revenue from operations", False),
        ("5020", "Hosting - Cost of Revenue", X, "cogs", "cogs_hosting", False, OP, "Other expenses", False),
        ("5030", "Customer Support - Cost of Revenue", X, "cogs", "cogs_support", False, OP, "Other expenses", False),
    ],
    "agency": [
        ("4030", "Retainer Revenue", I, "revenue", "revenue_retainers", False, OP, "Revenue from operations", False),
        ("4031", "Project Revenue", I, "revenue", "revenue_projects", False, OP, "Revenue from operations", False),
        ("5030", "Freelancers and Subcontractors", X, "cogs", "cogs_subcontractors", False, OP, "Other expenses", False),
    ],
    "manufacturing": [
        ("1410", "Raw Materials", A, "inventory", "inventory_raw", False, OP, "Inventories", False),
        ("1420", "Work in Progress", A, "inventory", "inventory_wip", False, OP, "Inventories", False),
        ("1430", "Finished Goods", A, "inventory", "inventory_finished", False, OP, "Inventories", False),
        ("5040", "Raw Materials Consumed", X, "cogs", "cogs_materials", False, OP, "Cost of materials consumed", False),
        ("5050", "Manufacturing Overheads", X, "cogs", "cogs_overheads", False, OP, "Other expenses", False),
        ("5060", "Freight Inward", X, "cogs", "freight_inward", False, OP, "Other expenses", False),
    ],
    "d2c": [
        ("4040", "Online Store Sales", I, "revenue", "revenue_online", False, OP, "Revenue from operations", False),
        ("4050", "Sales Returns and Refunds", I, "revenue", "sales_returns", False, OP, "Revenue from operations", True),
        ("5070", "Packaging", X, "cogs", "cogs_packaging", False, OP, "Other expenses", False),
        ("5080", "Shipping and Logistics", X, "cogs", "cogs_shipping", False, OP, "Other expenses", False),
        ("6215", "Marketplace Commissions", X, "opex", "marketplace_fees", False, OP, "Other expenses", False),
    ],
    "other": [],
}

NON_CURRENT_SUBTYPES = frozenset({"deposit", "fixed_asset", "intangible", "provision_long", "loan_long", "director_loan"})
QUICK_ASSET_SUBTYPES = frozenset({"cash", "bank", "receivable"})


def template(industry: str) -> list[Row]:
    return BASE + EXTRAS.get(industry, [])


async def seed_chart_of_accounts(tx: Tx, industry: str = "saas") -> int:
    """Create the chart for the current tenant. Idempotent: existing codes are left alone."""
    created = 0
    for code, name, typ, subtype, key, is_cash, cf, head, contra in template(industry):
        created += await tx.execute(
            "INSERT INTO accounts (org_id, code, name, type, subtype, system_key, is_cash, cash_flow_category, "
            " schedule_iii_head, is_contra) "
            "VALUES (app.current_org(), %(c)s, %(n)s, %(t)s, %(s)s, %(k)s, %(cash)s, %(cf)s, %(h)s, %(contra)s) "
            "ON CONFLICT DO NOTHING",
            {"c": code, "n": name, "t": typ, "s": subtype, "k": key, "cash": is_cash, "cf": cf, "h": head, "contra": contra},
        )
    return created


def template_preview(industry: str) -> list[dict[str, Any]]:
    return [{"code": r[0], "name": r[1], "type": r[2], "subtype": r[3], "system_key": r[4]} for r in template(industry)]

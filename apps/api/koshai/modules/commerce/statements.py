"""Card statement parsing: bytes in, strictly validated rows out.

Statements are untrusted data. Nothing here touches the database or the ledger; the output is a
list of ``ParsedRow`` (date, description, signed amount in paise, optional reference) that the
cards service de-duplicates and stores.

* CSV is bank-agnostic: a per-card ``CsvMapping`` names the columns; without one the header is
  recognised from common synonyms.
* PDF text comes either from the AI gateway (markdown) or from ``pypdf``; both go through the
  same deterministic table / line parser. Model output is data — a row that does not parse is an
  error, never a guess.
* A full card number anywhere in a statement stops the import before anything is stored.
* Amounts are parsed with ``koshai.core.money.to_minor``: no floats.
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from pydantic import StringConstraints, model_validator

from koshai.core.clock import today_ist
from koshai.core.errors import Invalid
from koshai.core.money import to_minor
from koshai.modules.commerce.common import CardSafeModel, find_card_number, luhn_valid

MAX_ROWS = 5000
MAX_PDF_PAGES = 200
HEADER_SEARCH_ROWS = 40

DATE_FORMATS: tuple[str, ...] = (
    "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d/%m/%y", "%d-%m-%y", "%Y-%m-%d",
    "%d %b %Y", "%d-%b-%Y", "%d %b %y", "%d-%b-%y", "%d %B %Y", "%d %b, %Y", "%m/%d/%Y",
)

_SYNONYMS: dict[str, frozenset[str]] = {
    "date": frozenset({"date", "transaction date", "txn date", "trans date", "tran date", "posting date",
                       "value date", "date of transaction"}),
    "description": frozenset({"description", "transaction details", "transaction detail", "details", "narration",
                              "particulars", "merchant", "transaction description", "transaction remarks",
                              "merchant name", "transaction particulars"}),
    "amount": frozenset({"amount", "amount (inr)", "amount(inr)", "amount (in rs.)", "amount (rs.)", "amount (rs)",
                         "transaction amount", "amount in inr", "amount (₹)", "billing amount"}),
    "debit": frozenset({"debit", "debit amount", "debits", "dr", "withdrawal", "debit (inr)", "spends"}),
    "credit": frozenset({"credit", "credit amount", "credits", "cr", "deposit", "credit (inr)", "payments"}),
    "direction": frozenset({"dr/cr", "cr/dr", "debit/credit", "type", "transaction type", "dr / cr", "drcr"}),
    "reference": frozenset({"reference", "reference no", "reference no.", "ref no", "ref no.", "reference number",
                            "ref", "ref. no.", "transaction id", "transaction reference"}),
}

ColumnName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class StatementError(Invalid):
    """The statement could not be read safely. Always a 422 with a specific ``code``."""


class CsvMapping(CardSafeModel):
    """Which column means what in a bank's CSV export. Saved per card after the first import."""

    date: ColumnName
    description: ColumnName
    amount: ColumnName | None = None
    debit: ColumnName | None = None
    credit: ColumnName | None = None
    direction: ColumnName | None = None
    reference: ColumnName | None = None
    date_format: str | None = None
    charges_are: Literal["positive", "negative"] = "positive"
    delimiter: Literal[",", ";", "\t", "|"] = ","

    @model_validator(mode="after")
    def _shape(self) -> CsvMapping:
        if self.amount and (self.debit or self.credit):
            raise ValueError("map either a single amount column or debit / credit columns, not both")
        if not self.amount and not (self.debit or self.credit):
            raise ValueError("map an amount column, or a debit and/or credit column")
        if self.date_format is not None and self.date_format not in DATE_FORMATS:
            raise ValueError("unsupported date_format; use one of: " + ", ".join(DATE_FORMATS))
        return self


@dataclass(frozen=True, slots=True)
class ParsedRow:
    txn_date: date
    description: str
    amount_minor: int  # signed: positive = owed to the issuer grows (purchase, fee); negative = refund / payment
    reference: str | None = None


# ---------------------------------------------------------------------------------------
# Cells
# ---------------------------------------------------------------------------------------
_DIGIT_RUN = re.compile(r"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])")
_DIRECTION = re.compile(r"(?i)^(?P<pre>cr|dr)\.?\s*|\s*(?P<post>cr|dr)\.?$")
_CURRENCY = re.compile(r"(?i)₹|\binr\b|\brs\.?")


def _key(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\ufeff", "").strip().lower())


def clean_text(text: str, limit: int = 500) -> str:
    """Collapse whitespace and blank out long digit runs that are not needed to recognise a merchant.

    Luhn-valid runs never get this far (the import is refused); this removes other 13–19 digit
    sequences so that no card-number-shaped string is ever stored in a description.
    """
    collapsed = re.sub(r"\s+", " ", text).strip()
    for _ in range(4):
        masked = _DIGIT_RUN.sub(lambda m: "•" * len(re.sub(r"[ -]", "", m.group(0))), collapsed)
        if masked == collapsed:
            break
        collapsed = masked
    return collapsed[:limit]


def parse_amount(cell: str) -> tuple[int, str | None]:
    """'1,234.50 Cr' -> (123450, 'cr'); '(250.00)' -> (-25000, None). Raises ValueError when not an amount."""
    text = _CURRENCY.sub("", cell).strip()
    direction: str | None = None
    match = _DIRECTION.search(text)
    if match:
        direction = (match.group("pre") or match.group("post")).lower()
        text = (text[: match.start()] + text[match.end():]).strip()
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1].strip()
    if text.endswith("-"):
        negative, text = True, text[:-1].strip()
    if text.startswith("+"):
        text = text[1:].strip()
    if not text or not re.match(r"^-?[0-9][0-9,]*(\.[0-9]{1,2})?$|^-?\.[0-9]{1,2}$", text):
        raise ValueError("not an amount")
    minor = to_minor(text)
    return (-minor if negative else minor), direction


def _parse_date(cell: str, fmt: str) -> date | None:
    try:
        return datetime.strptime(re.sub(r"\s+", " ", cell.strip()), fmt).date()
    except ValueError:
        return None


def _plausible(day: date) -> bool:
    return date(2000, 1, 1) <= day <= today_ist() + timedelta(days=45)


def _detect_date_format(cells: list[str]) -> str | None:
    for fmt in DATE_FORMATS:
        parsed = [_parse_date(cell, fmt) for cell in cells]
        if all(d is not None and _plausible(d) for d in parsed):
            return fmt
    return None


_GROUPED_DIGITS = re.compile(r"[0-9]+(?:[ -][0-9]+)*")


def has_card_number(text: str) -> bool:
    """Stricter than ``common.find_card_number`` for free text.

    In a statement line a card number is often followed by more digits ('4111 1111 1111 1111 250.00'),
    which a single greedy match would swallow into one over-long, non-Luhn run. Here every window of whole
    digit groups totalling 13–19 digits is Luhn-tested, so the number is found wherever the line breaks.
    """
    if find_card_number(text):
        return True
    for run in _GROUPED_DIGITS.finditer(text):
        groups = re.split(r"[ -]", run.group(0))
        if len(groups) < 2:
            continue
        for start in range(len(groups)):
            digits = ""
            for group in groups[start:]:
                digits += group
                if len(digits) > 19:
                    break
                if len(digits) >= 13 and len(set(digits)) > 1 and luhn_valid(digits):
                    return True
    return False


def assert_no_card_number(lines: list[str], what: str) -> None:
    for number, line in enumerate(lines, start=1):
        if has_card_number(line):
            # The offending text is never included in the message, the logs or the audit trail.
            raise StatementError(
                f"Line {number} of the {what} contains what looks like a full card number. KoshAI never stores "
                "card numbers — remove or mask it (keep only the last four digits) and upload again.",
                code="card_number_in_statement", details={"line": number})


# ---------------------------------------------------------------------------------------
# Tables (CSV and markdown share this)
# ---------------------------------------------------------------------------------------
def _auto_mapping(header: list[str]) -> CsvMapping | None:
    found: dict[str, str] = {}
    for cell in header:
        key = _key(cell)
        for field, names in _SYNONYMS.items():
            if key in names and field not in found:
                found[field] = cell.strip()
    if "date" not in found or "description" not in found:
        return None
    if "amount" in found:
        found.pop("debit", None)
        found.pop("credit", None)
    elif "debit" not in found and "credit" not in found:
        return None
    else:
        found.pop("direction", None)
    return CsvMapping(**found)


def _locate(header: list[str], name: str | None) -> int | None:
    if name is None:
        return None
    wanted = _key(name)
    for index, cell in enumerate(header):
        if _key(cell) == wanted:
            return index
    return None


def _find_header(table: list[list[str]], mapping: CsvMapping | None) -> tuple[int, CsvMapping] | None:
    for index, row in enumerate(table[:HEADER_SEARCH_ROWS]):
        if mapping is not None:
            if _locate(row, mapping.date) is not None and _locate(row, mapping.description) is not None:
                return index, mapping
        else:
            guessed = _auto_mapping(row)
            if guessed is not None:
                return index, guessed
    return None


def rows_from_table(table: list[list[str]], mapping: CsvMapping | None, *, what: str) -> tuple[list[ParsedRow], CsvMapping]:
    located = _find_header(table, mapping)
    if located is None:
        if mapping is not None:
            raise StatementError(
                f"The {what} has no header row with the columns '{mapping.date}' and '{mapping.description}'. "
                "Check the column mapping saved for this card.", code="statement_mapping_mismatch")
        raise StatementError(
            f"Could not recognise the columns of this {what}. Tell KoshAI which columns hold the date, "
            "description and amount (column mapping).", code="statement_mapping_required")
    header_index, used = located
    header = table[header_index]
    columns = {name: _locate(header, getattr(used, name)) for name in
               ("date", "description", "amount", "debit", "credit", "direction", "reference")}
    for name in ("amount", "debit", "credit", "direction", "reference"):
        if getattr(used, name) is not None and columns[name] is None:
            raise StatementError(f"The {what} has no column named '{getattr(used, name)}'.",
                                 code="statement_mapping_mismatch")
    date_col, desc_col = columns["date"], columns["description"]
    assert date_col is not None and desc_col is not None

    body = [(header_index + 2 + offset, row) for offset, row in enumerate(table[header_index + 1:])
            if any(c.strip() for c in row)]
    dated = [(line, row) for line, row in body if re.search(r"[0-9]", _cell(row, date_col))]
    if not dated:
        raise StatementError(f"The {what} has no transactions.", code="statement_empty")
    if len(dated) > MAX_ROWS:
        raise StatementError(f"The {what} has more than {MAX_ROWS} rows; split it by month.", code="statement_too_large")
    fmt = used.date_format or _detect_date_format([_cell(row, date_col) for _, row in dated])
    if fmt is None:
        raise StatementError(f"Could not work out the date format used in this {what}. Set it in the column mapping.",
                             code="statement_date_format")
    used = used.model_copy(update={"date_format": fmt})

    out: list[ParsedRow] = []
    for line, row in dated:
        day = _parse_date(_cell(row, date_col), fmt)
        if day is None or not _plausible(day):
            raise StatementError(f"Row {line}: the date does not match the format {fmt}.",
                                 code="statement_bad_row", details={"row": line, "column": used.date})
        try:
            amount = _row_amount(row, columns, used)
        except ValueError as exc:
            raise StatementError(f"Row {line}: {exc}.", code="statement_bad_row", details={"row": line}) from None
        if amount is None:
            continue  # a dated line carrying no money (opening balance note, blank amount)
        description = clean_text(_cell(row, desc_col))
        if not description:
            raise StatementError(f"Row {line}: the description is empty.", code="statement_bad_row", details={"row": line})
        reference = clean_text(_cell(row, columns["reference"]), 80) or None
        out.append(ParsedRow(day, description, amount, reference))
    if not out:
        raise StatementError(f"The {what} has no transactions.", code="statement_empty")
    return out, used


def _cell(row: list[str], index: int | None) -> str:
    return row[index].strip() if index is not None and index < len(row) else ""


def _row_amount(row: list[str], columns: dict[str, int | None], mapping: CsvMapping) -> int | None:
    """Signed amount of one table row, or ``None`` when the row carries no money."""
    if mapping.amount is not None:
        raw = _cell(row, columns["amount"])
        if not raw:
            return None
        value, direction = parse_amount(raw)
        if value == 0:
            return None
        if mapping.direction is not None:
            flag = _key(_cell(row, columns["direction"]))
            if flag in ("c", "cr", "cr.", "credit"):
                direction = "cr"
            elif flag in ("d", "dr", "dr.", "debit"):
                direction = "dr"
            else:
                raise ValueError("the debit/credit indicator is neither Dr nor Cr")
        if direction is not None:
            return abs(value) if direction == "dr" else -abs(value)
        return value if mapping.charges_are == "positive" else -value
    debit_raw = _cell(row, columns["debit"]) if mapping.debit else ""
    credit_raw = _cell(row, columns["credit"]) if mapping.credit else ""
    debit = abs(parse_amount(debit_raw)[0]) if debit_raw else 0
    credit = abs(parse_amount(credit_raw)[0]) if credit_raw else 0
    if debit and credit:
        raise ValueError("both a debit and a credit amount are present")
    if debit:
        return debit
    if credit:
        return -credit
    return None


# ---------------------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------------------
def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise StatementError("The file is not readable text. Export the statement as CSV (UTF-8) or PDF.",
                         code="statement_unreadable")


def _guess_delimiter(text: str) -> str:
    sample = [line for line in text.splitlines()[:HEADER_SEARCH_ROWS] if line.strip()]
    best, best_score = ",", 0
    for delimiter in (",", ";", "\t", "|"):
        score = max((line.count(delimiter) for line in sample), default=0)
        if score > best_score:
            best, best_score = delimiter, score
    return best


def parse_csv(data: bytes, mapping: CsvMapping | None) -> tuple[list[ParsedRow], CsvMapping]:
    text = _decode(data)
    if "\x00" in text:
        raise StatementError("The file is not a text CSV.", code="statement_unreadable")
    assert_no_card_number(text.splitlines(), "file")
    delimiter = mapping.delimiter if mapping is not None else _guess_delimiter(text)
    try:
        table = [list(row) for row in csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)]
    except csv.Error:
        raise StatementError("The CSV file is malformed.", code="statement_unreadable") from None
    rows, used = rows_from_table(table, mapping, what="CSV file")
    return rows, used.model_copy(update={"delimiter": delimiter})


# ---------------------------------------------------------------------------------------
# PDF (text or markdown produced from it)
# ---------------------------------------------------------------------------------------
def pdf_is_encrypted(data: bytes) -> bool:
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        return bool(PdfReader(io.BytesIO(data)).is_encrypted)
    except (PyPdfError, ValueError, OSError, KeyError, RecursionError):
        raise StatementError("This PDF is damaged and cannot be read.", code="statement_unreadable") from None


def pdf_text(data: bytes) -> str:
    """Plain text of a PDF via pypdf — the deterministic fallback when no document model is configured."""
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError

    try:
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > MAX_PDF_PAGES:
            raise StatementError(f"The PDF has more than {MAX_PDF_PAGES} pages.", code="statement_too_large")
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except StatementError:
        raise
    except (PyPdfError, ValueError, OSError, KeyError, RecursionError, AttributeError, TypeError):
        raise StatementError("This PDF is damaged and cannot be read.", code="statement_unreadable") from None


_MD_SEPARATOR = re.compile(r"^\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?$")
_TEXT_LINE = re.compile(
    r"^\s*(?P<date>\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}[ -][A-Za-z]{3,9},?[ -]\d{2,4})\s+"
    r"(?P<body>.+?)\s+(?P<amount>\(?-?(?:₹|Rs\.?|INR)?\s?[0-9][0-9,]*\.[0-9]{2}\)?-?)\s*(?P<dir>CR|DR|Cr|Dr|cr|dr|C|D)?\s*$")
_STARTS_WITH_DATE = re.compile(
    r"^\s*(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}|\d{1,2}[ -][A-Za-z]{3,9},?[ -]\d{2,4})\s")
_HAS_AMOUNT = re.compile(r"[0-9]\.[0-9]{2}(?![0-9])")


def _markdown_tables(markdown: str) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []
    for raw in markdown.splitlines():
        line = raw.strip()
        if line.startswith("|") and line.count("|") >= 2:
            if _MD_SEPARATOR.match(line):
                continue
            current.append([c.strip().replace("\\|", "|") for c in line.strip("|").split("|")])
        elif current:
            tables.append(current)
            current = []
    if current:
        tables.append(current)
    return tables


def parse_text(text: str, *, what: str = "PDF") -> list[ParsedRow]:
    """Transactions from free text: one per line, '<date> <description> <amount> [Cr|Dr]'."""
    lines = text.splitlines()
    assert_no_card_number(lines, what)
    candidates: list[tuple[int, re.Match[str]]] = []
    unreadable: list[int] = []
    for number, line in enumerate(lines, start=1):
        if not _STARTS_WITH_DATE.match(line) or not _HAS_AMOUNT.search(line):
            continue
        match = _TEXT_LINE.match(line)
        if match is None:
            unreadable.append(number)
        else:
            candidates.append((number, match))
    if unreadable:
        raise StatementError(
            f"{len(unreadable)} line(s) of this {what} look like transactions but could not be read reliably. "
            "Nothing was imported — upload the statement as CSV instead.",
            code="statement_partially_unreadable", details={"lines": unreadable[:20]})
    if not candidates:
        raise StatementError(f"No transactions were found in this {what}. Upload the statement as CSV instead.",
                             code="statement_empty")
    if len(candidates) > MAX_ROWS:
        raise StatementError(f"The {what} has more than {MAX_ROWS} transactions; split it by month.",
                             code="statement_too_large")
    fmt = _detect_date_format([m.group("date") for _, m in candidates])
    if fmt is None:
        raise StatementError(f"Could not work out the date format used in this {what}.", code="statement_date_format")
    out: list[ParsedRow] = []
    for number, match in candidates:
        day = _parse_date(match.group("date"), fmt)
        assert day is not None
        try:
            value, direction = parse_amount(match.group("amount"))
        except ValueError:
            raise StatementError(f"Line {number}: the amount could not be read.", code="statement_bad_row",
                                 details={"line": number}) from None
        if match.group("dir"):
            direction = "cr" if match.group("dir").lower().startswith("c") else "dr"
        if value == 0:
            continue
        amount = (abs(value) if direction == "dr" else -abs(value)) if direction else value
        description = clean_text(match.group("body"))
        if description:
            out.append(ParsedRow(day, description, amount, None))
    if not out:
        raise StatementError(f"No transactions were found in this {what}.", code="statement_empty")
    return out


def parse_markdown(markdown: str, mapping: CsvMapping | None = None) -> list[ParsedRow]:
    """Transactions from model-produced markdown. Tables are read like a CSV; otherwise line by line."""
    assert_no_card_number(markdown.splitlines(), "PDF")
    rows: list[ParsedRow] = []
    for table in _markdown_tables(markdown):
        use = mapping if mapping is not None and _find_header(table, mapping) is not None else None
        if use is None and _find_header(table, None) is None:
            continue  # not a transaction table (summary box, reward points, ...)
        parsed, _ = rows_from_table(table, use, what="PDF")
        rows.extend(parsed)
    if rows:
        if len(rows) > MAX_ROWS:
            raise StatementError(f"The PDF has more than {MAX_ROWS} transactions; split it by month.",
                                 code="statement_too_large")
        return rows
    return parse_text(markdown)

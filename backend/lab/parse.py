"""Reads a machine's CSV file.

Code does everything it can be sure of: layout, numbers, units, dates, exact names. Whatever is left
(an unknown column name, an unknown word) becomes a question for a person. Nothing is guessed silently.
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, localcontext

from .sheet import SHEETS, Invalid, clean_fields, clean_row_id, plain_number

MAX_ROWS = 300
MAX_COLUMNS = 40
ID = "Sample ID"
SKIP = ""  # what we store when a person says "leave this out"

# Column names we are sure about, without their unit, reduced to letters and numbers.
SURE = {
    "sampleid": ID,
    "samplename": "Name",
    "name": "Name",
    "type": "Type",
    "sampletype": "Type",
    "status": "Status",
    "samplestatus": "Status",
    "amount": "Amount mL",
    "volume": "Amount mL",
    "concentration": "Concentration mg/mL",
    "conc": "Concentration mg/mL",
    "freezer": "Freezer",
    "collected": "Collected",
    "collectiondate": "Collected",
}
# How many of our unit is one of theirs.
UNITS = {
    "Amount mL": {"l": "1000", "ml": "1", "ul": "0.001", "nl": "0.000001"},
    "Concentration mg/mL": {
        "mg/ml": "1", "ug/ml": "0.001", "ng/ml": "0.000001", "g/l": "1", "mg/l": "0.001",
        "ng/ul": "0.001", "ug/ul": "1", "g/ml": "1000", "mg/dl": "0.01", "g/dl": "10",
    },
}  # fmt: skip
ALL_UNITS = {unit for units in UNITS.values() for unit in units}
BLANK = {"", "-", "--", "n/a", "na", "null", "none"}


def simple(text: str) -> str:
    return " ".join(text.lower().split())


def _unit(text: str) -> str:
    return re.sub(r"\s", "", text.lower().replace("µ", "u").replace("μ", "u")).replace("per", "/")


def split_unit(header: str) -> tuple[str, str | None]:
    """'Vol (uL)' -> ('Vol', 'ul'). A bracket that isn't a unit we know comes back as '?'."""
    text = re.sub(r"[_ ]per[_ ]", "/", header.strip(), flags=re.IGNORECASE)
    if found := re.fullmatch(r"(.*?)[\s_]*[(\[]([^)\]]*)[)\]]", text):
        unit = _unit(found[2])
        return found[1], unit if unit in ALL_UNITS else "?"
    parts = re.split(r"[\s_,]+", text)
    if len(parts) > 1 and _unit(parts[-1]) in ALL_UNITS:
        return " ".join(parts[:-1]), _unit(parts[-1])
    return text, None


@dataclass(frozen=True)
class Table:
    machine: str
    fingerprint: str  # files with the same column names come from the same kind of machine
    headers: list[str]
    rows: list[tuple[int, list[str]]]  # (line number, cells)

    def values(self, header: str) -> list[str]:
        at = self.headers.index(header)
        found = (cells[at].strip() for _, cells in self.rows if len(cells) == len(self.headers))
        return list(dict.fromkeys(value for value in found if value.lower() not in BLANK))


def read_table(data: bytes) -> Table:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Invalid("This file isn't plain text. Export it as CSV (UTF-8)") from None
    if "\0" in text:
        raise Invalid("This file isn't plain text. Export it as CSV (UTF-8)")
    best: tuple[int, str, int, list] | None = None
    for delimiter in ",;\t|":
        reader = csv.reader(text.splitlines(), delimiter=delimiter)
        try:
            lines = [(reader.line_num, cells) for cells in reader if any(cell.strip() for cell in cells)]
        except csv.Error:
            continue
        widths = Counter(len(cells) for _, cells in lines if len(cells) > 1)
        if widths:
            width, count = max(widths.items(), key=lambda w: (w[0] - 1) * w[1])
            if best is None or (width - 1) * count > best[0]:
                best = ((width - 1) * count, delimiter, width, lines)
    if best is None:
        raise Invalid("No table found in this file")
    _, _, width, lines = best
    start = next(i for i, (_, cells) in enumerate(lines) if len(cells) == width)
    headers = [cell.strip() for cell in lines[start][1]]
    rows = lines[start + 1 :]
    if width > MAX_COLUMNS:
        raise Invalid(f"This file has more than {MAX_COLUMNS} columns")
    if any(not header or len(header) > 80 or re.fullmatch(r"[\d.,/:\s-]+", header) for header in headers):
        raise Invalid("The table has no row of column names, or one of the names is missing")
    if len({simple(header) for header in headers}) != width:
        raise Invalid("Two columns in this file have the same name")
    if not rows:
        raise Invalid("The table is empty")
    if len(rows) > MAX_ROWS:
        raise Invalid(f"This file has more than {MAX_ROWS} rows")
    machine = ""
    for _, cells in lines[:start]:
        line = " ".join(cell.strip() for cell in cells if cell.strip())
        if found := re.match(
            r"#?\s*(?:instrument|machine|device|analy[sz]er)\s*[:=]?\s+(.+)", line, re.IGNORECASE
        ):
            machine = found[1].strip()[:60]
            break
    key = "\n".join(sorted(simple(header) for header in headers))
    return Table(machine, hashlib.sha256(key.encode()).hexdigest()[:24], headers, rows)


@dataclass
class Plan:
    columns: dict[str, str] = field(default_factory=dict)  # header -> our column, or SKIP
    words: dict[str, dict[str, str]] = field(default_factory=dict)  # our column -> their word -> our word
    ask_columns: list[str] = field(default_factory=list)
    ask_words: list[tuple[str, str]] = field(default_factory=list)  # (our column, their word)
    learned: int = 0  # answers that came from an earlier file


def unit_factor(header: str, column: str) -> Decimal:
    """Raises when the unit in the file can't be turned into ours."""
    if column not in UNITS:
        return Decimal(1)
    unit = split_unit(header)[1]
    if unit is None:
        return Decimal(1)  # only reached after a person agreed to our unit
    if unit not in UNITS[column]:
        raise Invalid(f"The unit in '{header}' can't be turned into {column.split()[-1]}")
    return Decimal(UNITS[column][unit])


def make_plan(table: Table, memory: dict | None, sheet: str = "samples") -> Plan:
    memory = memory or {"columns": {}, "words": {}}
    choices = {c.name: c.choices for c in SHEETS[sheet] if c.type == "CHOICE"}
    plan = Plan()
    for header in table.headers:
        if (known := memory["columns"].get(simple(header))) is not None:
            plan.columns[header] = known
            plan.learned += 1
            continue
        base, unit = split_unit(header)
        sure = SURE.get(re.sub(r"[^a-z0-9]", "", base.lower()))
        # A number without a unit is not certain, so it stays a question.
        if sure and (sure not in UNITS or unit in UNITS[sure]):
            plan.columns[header] = sure
        else:
            plan.ask_columns.append(header)
    used = Counter(column for column in plan.columns.values() if column)
    for header, column in list(plan.columns.items()):
        if used[column] > 1:
            del plan.columns[header]
            plan.ask_columns.append(header)
    for header, column in plan.columns.items():
        if column not in choices:
            continue
        plan.words[column] = {}
        for raw in table.values(header):
            exact = next((c for c in choices[column] if c.lower() == raw.lower()), None)
            learned = memory["words"].get(column, {}).get(simple(raw))
            if exact:
                plan.words[column][simple(raw)] = exact
            elif learned is not None:
                plan.words[column][simple(raw)] = learned
                plan.learned += 1
            elif (column, simple(raw)) not in [(c, simple(r)) for c, r in plan.ask_words]:
                plan.ask_words.append((column, raw))
    return plan


NAMED_MONTH = ("%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%b %d %Y", "%d-%B-%Y", "%d %B %Y", "%B %d, %Y")


def _slashes(raw: str) -> tuple[int, int, int] | None:
    found = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", raw)
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def day_first(values: list[str]) -> bool | None:
    """03/04/2026 could be April or March. Another date in the same column often settles it."""
    parts = [p for value in values if (p := _slashes(value))]
    first, second = any(p[0] > 12 for p in parts), any(p[1] > 12 for p in parts)
    return first if first != second else None


def read_date(raw: str, days_first: bool | None) -> str:
    raw = re.sub(r"[T ]\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?(Z|\s?[ap]m)?$", "", raw, flags=re.IGNORECASE)
    try:
        if found := re.fullmatch(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})", raw):
            return date(int(found[1]), int(found[2]), int(found[3])).isoformat()
        if parts := _slashes(raw):
            one, two, year = parts
            if one != two and days_first is None:
                raise Invalid(f"'{raw}' could be two different dates")
            return date(year, two if days_first else one, one if days_first else two).isoformat()
    except ValueError as problem:
        if isinstance(problem, Invalid):
            raise
        raise Invalid(f"'{raw[:40]}' is not a real date") from None
    for shape in NAMED_MONTH:
        try:
            return datetime.strptime(raw, shape).date().isoformat()
        except ValueError:
            continue
    raise Invalid(f"'{raw[:40]}' is not a date we can read")


def read_number(raw: str, column: str, factor: Decimal) -> str:
    # '5 mL' inside a cell: that unit wins over the one in the header.
    if (found := re.fullmatch(r"([\d.]+(?:[eE][+-]?\d+)?)\s*([a-zA-Zµμ/]+)", raw)) and _unit(
        found[2]
    ) in ALL_UNITS:
        if _unit(found[2]) not in UNITS[column]:
            raise Invalid(f"the unit in '{raw[:40]}' can't be turned into {column.split()[-1]}")
        raw, factor = found[1], Decimal(UNITS[column][_unit(found[2])])
    with localcontext() as context:
        context.prec = 60
        return plain_number(str(Decimal(plain_number(raw)) * factor))


def read_rows(table: Table, plan: Plan, sheet: str = "samples") -> tuple[list[dict], list[dict]]:
    """Returns (good rows, problems). A bad row never stops the good ones."""
    if ID not in plan.columns.values():
        raise Invalid("No column was marked as the Sample ID")
    kinds = {column.name: column.type for column in SHEETS[sheet]}
    factors = {h: unit_factor(h, c) for h, c in plan.columns.items() if c in UNITS}
    order = {h: day_first(table.values(h)) for h, c in plan.columns.items() if kinds.get(c) == "DATE"}
    rows, problems = [], []
    seen = Counter()
    at = next(i for i, h in enumerate(table.headers) if plan.columns.get(h) == ID)
    for _, cells in table.rows:
        if len(cells) == len(table.headers):
            seen[cells[at].strip()] += 1
    for line, cells in table.rows:
        row_id = ""
        try:
            if len(cells) != len(table.headers):
                raise Invalid(
                    f"This line has {len(cells)} cells, but the table has {len(table.headers)} columns"
                )
            row_id = clean_row_id(cells[at])
            if seen[row_id] > 1:
                raise Invalid(
                    f"{row_id} is in this file {seen[row_id]} times, so we can't tell which one is right"
                )
            fields = {}
            for header, cell in zip(table.headers, cells):
                column, raw = plan.columns.get(header, SKIP), cell.strip()
                # An empty cell means the machine has nothing to say. It never erases a value.
                if column in (SKIP, ID) or raw.lower() in BLANK:
                    continue
                try:
                    if kinds[column] == "NUMBER":
                        fields[column] = read_number(raw, column, factors[header])
                    elif kinds[column] == "DATE":
                        fields[column] = read_date(raw, order[header])
                    elif kinds[column] == "CHOICE":
                        fields[column] = plan.words[column][simple(raw)]
                        if fields[column] == SKIP:
                            raise Invalid(f"'{raw[:40]}' was marked as unclear")
                    else:
                        fields[column] = raw
                except Invalid as problem:
                    raise Invalid(f"{column}: {problem}") from None
            rows.append({"line": line, "rowId": row_id, "fields": clean_fields(sheet, fields, partial=True)})
        except Invalid as problem:
            problems.append({"line": line, "rowId": row_id, "problem": str(problem)})
    return rows, problems

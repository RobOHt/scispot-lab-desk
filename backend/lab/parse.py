"""Reads a machine's CSV file.

Code does everything it can be sure of: layout, numbers, units, dates, exact names. Whatever is left
(an unknown column name, an unknown word) becomes a question for a person. Nothing is guessed silently.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, localcontext

from .sheet import SHEETS, Invalid, clean_row_id, clean_value, plain_number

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
    "Amount mL": {"l": "1000", "ml": "1", "ul": "0.001", "nl": "0.000001", "cl": "10", "dl": "100"},
    "Concentration mg/mL": {
        "mg/ml": "1", "ug/ml": "0.001", "ng/ml": "0.000001", "g/l": "1", "mg/l": "0.001",
        "ng/ul": "0.001", "ug/ul": "1", "g/ml": "1000", "mg/dl": "0.01", "g/dl": "10", "pg/ml": "0.000000001", "pg/ul": "0.000001", "ng/l": "0.000000001", "ug/l": "0.000001",
    },
}  # fmt: skip
ALL_UNITS = {unit for units in UNITS.values() for unit in units}
BLANK = {"", "-", "--", "n/a", "na", "null", "none"}


def simple(text: str) -> str:
    return " ".join(text.lower().split())


def _unit(text: str) -> str:
    return re.sub(r"\s", "", text.lower().replace("µ", "u").replace("μ", "u"))


# Anything that looks like a unit but isn't in our table: 'nM', 'cells/uL', '%', 'ppm', 'IU'.
LOOKS_LIKE_UNIT = re.compile(
    r".*/.*|%|pp[mbt]|[pnumcdk]?(g|l|m|mol|iu)|cells?|copies|cfu|od\d*|au|rfu|x\d+|x?10\^?\d+"
)


def split_unit(header: str) -> tuple[str, str | None]:
    """'Vol (uL)' -> ('Vol', 'ul'). A unit we can't convert comes back as '?', and no unit at all as None."""
    text = re.sub(r"[_ ]per[_ ]", "/", header.strip(), flags=re.IGNORECASE)
    words, units = [], []
    for bracket, word in re.findall(r"[(\[{]([^)\]}]*)[)\]}]|([^\s_,;()\[\]{}]+)", text):
        part = _unit(bracket or word).strip(".:")
        if part in ALL_UNITS:
            units.append(part)
        elif bracket or LOOKS_LIKE_UNIT.fullmatch(part):
            units.append("?")
        elif word:
            words.append(word)
    if not units:
        return text, None
    return " ".join(words), units[0] if len(set(units)) == 1 else "?"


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


def _text(data: bytes) -> str:
    try:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = data.decode("utf-16")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp1252")  # how older Windows programs save 'µ'
    except UnicodeDecodeError:
        text = "\0"
    if re.search(r"[\x00-\x08\x0e-\x1f\x7f]", text):
        raise Invalid("This file isn't plain text. Export it as CSV")
    return text


def _lines(text: str, delimiter: str) -> list[tuple[int, list[str]]]:
    """strict: a quote that is never closed is an error, not a cell that swallows the lines below it."""
    reader, lines, last = csv.reader(io.StringIO(text, newline=""), delimiter=delimiter, strict=True), [], 0
    for cells in reader:
        if any("\n" in cell and delimiter in cell for cell in cells):
            raise csv.Error("a quote runs over several lines")
        if any(cell.strip() for cell in cells):
            lines.append((last + 1, [" ".join(cell.split()) for cell in cells]))
        last = reader.line_num
    return lines


def read_table(data: bytes) -> Table:
    text = _text(data)
    best: tuple[int, str, int, list] | None = None
    broken = ""
    for delimiter in ",;\t|":
        try:
            lines = _lines(text, delimiter)
        except csv.Error:
            broken += delimiter
            continue
        widths = Counter(len(cells) for _, cells in lines if len(cells) > 1)
        if widths:
            width, count = max(widths.items(), key=lambda w: (w[0] - 1) * w[1])
            if best is None or (width - 1) * count > best[0]:
                best = ((width - 1) * count, delimiter, width, lines)
    if any(text.count(d) > (text.count(best[1]) if best else 0) for d in broken):
        raise Invalid(
            "A quote mark in this file is opened but never closed, so we can't tell where its cells end"
        )
    if best is None:
        raise Invalid("No table found in this file")
    _, _, width, lines = best
    # Many programs end every line with an extra separator. Drop columns that are empty from top to bottom.
    while width > 1 and all(not cells[-1] for _, cells in lines if len(cells) == width):
        lines = [(n, cells[:-1] if len(cells) == width else cells) for n, cells in lines]
        width -= 1
    if width < 2:
        raise Invalid("No table found in this file")
    start = next((i for i, (_, cells) in enumerate(lines) if len(cells) == width and all(cells)), None)
    no_names = Invalid("The table has no row of column names, or one of the names is missing")
    if start is None:
        raise no_names
    for _, cells in lines[:start]:
        filled = sum(map(bool, cells))
        # A line above that is nearly as full as the table is probably the real row of names.
        if filled > width / 2 and filled >= 2 and len(cells) >= width - 1 and width > 2:
            raise Invalid(
                "The column names don't line up with the lines below them, or one of the names is missing"
            )
    headers = lines[start][1]
    rows = lines[start + 1 :]
    if width > MAX_COLUMNS:
        raise Invalid(f"This file has more than {MAX_COLUMNS} columns")
    if any(len(header) > 80 or re.fullmatch(r"[\d.,/:\s-]+", header) for header in headers):
        raise no_names
    if len({simple(header) for header in headers}) != width:
        raise Invalid("Two columns in this file have the same name")
    if not rows:
        raise Invalid("The table is empty")
    if len(rows) > MAX_ROWS:
        raise Invalid(f"This file has more than {MAX_ROWS} rows")
    machine = ""
    for _, cells in lines[:start]:
        line = " ".join(cell for cell in cells if cell)
        if found := re.match(
            r"#?\s*(?:instrument|machine|device|analy[sz]er)\s*[:=]?\s+(.+)", line, re.IGNORECASE
        ):
            machine = found[1].strip()[:60]
            break
    # Two machines can use the same column names and mean different things, so the name counts too.
    key = "\n".join([simple(machine), *sorted(simple(header) for header in headers)])
    return Table(machine, hashlib.sha256(key.encode()).hexdigest()[:24], headers, rows)


@dataclass
class Plan:
    columns: dict[str, str] = field(default_factory=dict)  # header -> our column, or SKIP
    units: dict[str, str] = field(default_factory=dict)  # header -> unit, for names without one
    words: dict[str, dict[str, str]] = field(default_factory=dict)  # our column -> their word -> our word
    ask_columns: list[str] = field(default_factory=list)
    ask_words: list[tuple[str, str]] = field(default_factory=list)  # (our column, their word)
    learned: int = 0  # answers that came from an earlier file


def unit_factor(header: str, column: str, said: str | None = None) -> Decimal:
    """said is the unit a person gave for a name without one. Never assumes a unit: it raises instead."""
    if column not in UNITS:
        return Decimal(1)
    unit = split_unit(header)[1] or said
    if unit is None:
        raise Invalid(f"Choose the unit of '{header}'")
    if unit not in UNITS[column]:
        raise Invalid(f"The unit in '{header}' can't be turned into {column.split()[-1]}")
    return Decimal(UNITS[column][unit])


def make_plan(table: Table, memory: dict | None, sheet: str = "samples") -> Plan:
    memory = memory or {"columns": {}, "words": {}}
    choices = {c.name: c.choices for c in SHEETS[sheet] if c.type == "CHOICE"}
    plan = Plan()
    for header in table.headers:
        if (known := memory["columns"].get(simple(header))) is not None:
            unit = memory.get("units", {}).get(simple(header))
            if known not in UNITS or split_unit(header)[1] or unit:
                plan.columns[header] = known
                plan.units |= {header: unit} if unit else {}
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


TIME = re.compile(r"[T ]\d{1,2}:\d{2}(:\d{2}(\.\d+)?)?(Z|\s?[ap]m)?$", re.IGNORECASE)


def _slashes(raw: str) -> tuple[int, int, int] | None:
    found = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", raw)
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def day_first(values: list[str]) -> bool | None:
    """03/04/2026 could be April or March. Another date in the same column often settles it."""
    parts = [p for value in values if (p := _slashes(TIME.sub("", value)))]
    first, second = any(p[0] > 12 for p in parts), any(p[1] > 12 for p in parts)
    return first if first != second else None


def read_date(raw: str, days_first: bool | None) -> str:
    raw = TIME.sub("", raw)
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
    """Returns (good rows, problems). A bad row never stops the good ones.

    A problem that a person can settle comes with options: the lines they can choose from.
    """
    if ID not in plan.columns.values():
        raise Invalid("No column was marked as the Sample ID")
    kinds = {column.name: column.type for column in SHEETS[sheet]}
    factors = {h: unit_factor(h, c, plan.units.get(h)) for h, c in plan.columns.items() if c in UNITS}
    order = {h: day_first(table.values(h)) for h, c in plan.columns.items() if kinds.get(c) == "DATE"}
    at = next(i for i, h in enumerate(table.headers) if plan.columns.get(h) == ID)
    names = {column.name: column for column in SHEETS[sheet]}

    def read_cell(header: str, column: str, raw: str) -> str:
        if kinds[column] == "NUMBER":
            raw = read_number(raw, column, factors[header])
        elif kinds[column] == "DATE":
            raw = read_date(raw, order[header])
        elif kinds[column] == "CHOICE":
            word, raw = raw, plan.words[column][simple(raw)]
            if raw == SKIP:
                raise Invalid(f"'{word[:40]}' was marked as unclear")
        return clean_value(names[column], raw)

    lines: dict[str, list[dict]] = {}
    problems = []
    for line, cells in table.rows:
        try:
            if len(cells) != len(table.headers):
                raise Invalid(
                    f"This line has {len(cells)} cells, but the table has {len(table.headers)} columns"
                )
            row_id = clean_row_id(cells[at])
        except Invalid as problem:
            problems.append({"line": line, "rowId": "", "problem": str(problem)})
            continue
        fields, bad = {}, []
        for header, cell in zip(table.headers, cells):
            column, raw = plan.columns.get(header, SKIP), cell.strip()
            # An empty cell means the machine has nothing to say. It never erases a value.
            if column in (SKIP, ID) or raw.lower() in BLANK:
                continue
            try:
                fields[column] = read_cell(header, column, raw)
            except Invalid as problem:
                bad.append(f"{column}: {str(problem).removeprefix(column).strip()}")
        lines.setdefault(row_id, []).append({"line": line, "fields": fields, "bad": bad})

    rows = []
    for row_id, found in lines.items():
        first = found[0]
        # The same line printed twice says the same thing twice. There is nothing to choose.
        same = all((other["fields"], other["bad"]) == (first["fields"], first["bad"]) for other in found)
        if same and not first["bad"]:
            rows.append({"line": first["line"], "rowId": row_id, "fields": first["fields"]})
            continue
        found = [first] if same else found
        problems.append(
            {
                "line": first["line"],
                "rowId": row_id,
                "problem": f"It's in this file {len(found)} times"
                if len(found) > 1
                else ". ".join(first["bad"]),
                # A line with nothing left to save is not worth offering.
                "options": [option for option in found if option["fields"]],
            }
        )
    problems.sort(key=lambda p: p["line"])
    return rows, problems

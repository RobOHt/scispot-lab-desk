"""Turns a machine's CSV file into rows. Only the header names and layout are guessed, never a value."""

from __future__ import annotations

import csv
import io
import re

from .sheet import Invalid, clean_fields, clean_row_id

MAX_ROWS = 500
ID = "Sample ID"
# Header names as different machines write them, reduced to letters and numbers.
NAMES = {
    ID: ("sampleid", "sample", "id", "samplenumber", "specimenid"),
    "Name": ("name", "samplename", "description"),
    "Type": ("type", "sampletype", "matrix"),
    "Status": ("status", "samplestatus", "qcstatus"),
    "Amount mL": ("amountml", "volumeml", "volml"),
    "Concentration mg/mL": ("concentrationmgml", "concmgml"),
    "Freezer": ("freezer", "location", "storagelocation"),
    "Collected": ("collected", "collectiondate", "datecollected"),
}
LOOKUP = {alias: name for name, aliases in NAMES.items() for alias in aliases}


def _column(header: str) -> str | None:
    return LOOKUP.get(re.sub(r"[^a-z0-9]", "", header.lower()))


def parse(data: bytes, sheet: str = "samples") -> tuple[list[dict], list[dict]]:
    """Returns (good rows, problems). A bad row never stops the good ones."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Invalid("This file isn't plain text. Export it as CSV (UTF-8)") from None
    lines = text.splitlines()
    # Machines often print a few lines about the run above the table.
    for start, line in enumerate(lines[:30]):
        delimiter = max(",;\t", key=line.count)
        headers = next(csv.reader([line], delimiter=delimiter), [])
        names = [_column(header) for header in headers]
        if ID in names and len([name for name in names if name]) >= 2:
            break
    else:
        raise Invalid("No table found. The file needs a Sample ID column and at least one other known column")
    known = [name for name in names if name]
    if len(known) != len(set(known)):
        raise Invalid("Two columns in this file mean the same thing")

    rows, problems, seen = [], [], set()
    reader = csv.reader(io.StringIO("\n".join(lines[start + 1 :])), delimiter=delimiter)
    for cells in reader:
        line_number = start + 1 + reader.line_num
        if not any(cell.strip() for cell in cells):
            continue
        if len(rows) + len(problems) >= MAX_ROWS:
            raise Invalid(f"This file has more than {MAX_ROWS} rows")
        try:
            if len(cells) != len(headers):
                raise Invalid(f"has {len(cells)} cells, but the header has {len(headers)}")
            raw = {name: cell for name, cell in zip(names, cells) if name}
            row_id = clean_row_id(raw.pop(ID))
            if row_id in seen:
                raise Invalid(f"{row_id} is in this file twice")
            seen.add(row_id)
            # An empty cell means the machine has nothing to say, not "erase it".
            fields = clean_fields(sheet, {k: v for k, v in raw.items() if v.strip()}, partial=True)
            rows.append({"line": line_number, "rowId": row_id, "fields": fields})
        except Invalid as problem:
            problems.append({"line": line_number, "problem": str(problem)})
    return rows, problems

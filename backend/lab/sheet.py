"""Column rules for a sheet. Every value passes through here before it can be proposed."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

ROW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # TEXT, NUMBER, CHOICE or DATE
    choices: tuple[str, ...] = ()
    required: bool = False


SAMPLES = (
    Column("Name", "TEXT", required=True),
    Column("Type", "CHOICE", ("Blood", "Plasma", "Serum", "DNA", "RNA"), required=True),
    Column("Status", "CHOICE", ("Received", "Accepted", "Flagged", "Rejected"), required=True),
    Column("Amount mL", "NUMBER"),
    Column("Concentration mg/mL", "NUMBER"),
    Column("Freezer", "TEXT"),
    Column("Collected", "DATE"),
)
SHEETS = {"samples": SAMPLES}


class Invalid(ValueError):
    """The person can fix this, so the message is written for them."""


def plain_number(raw: str) -> str:
    """'1.5e-4' becomes '0.00015'. Kept as text, so no digit is lost to floating point."""
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise Invalid(f"'{raw[:40]}' is not a number") from None
    if not value.is_finite():
        raise Invalid(f"'{raw[:40]}' is not a number")
    if value < 0:
        raise Invalid("can't be below zero")
    if value and (value.adjusted() > 14 or value.as_tuple().exponent < -30):
        raise Invalid("is too large or too precise")
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def clean_value(column: Column, raw: object) -> str:
    if raw is not None and not isinstance(raw, (str, int, float)) or isinstance(raw, bool):
        raise Invalid(f"{column.name} must be text or a number")
    text = "" if raw is None else str(raw).strip()
    if text == "":
        if column.required:
            raise Invalid(f"{column.name} is missing")
        return ""
    if len(text) > 200:
        raise Invalid(f"{column.name} is longer than 200 characters")
    if column.type == "NUMBER":
        try:
            return plain_number(text)
        except Invalid as problem:
            raise Invalid(f"{column.name} {problem}") from None
    if column.type == "CHOICE":
        for choice in column.choices:
            if choice.lower() == text.lower():
                return choice
        raise Invalid(f"{column.name} must be one of: {', '.join(column.choices)}")
    if column.type == "DATE":
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            raise Invalid(f"{column.name} must look like 2026-12-24") from None
    return text


def clean_row_id(raw: object) -> str:
    text = str(raw or "").strip()
    if not ROW_ID.fullmatch(text):
        raise Invalid("Sample ID must be 1 to 64 letters, numbers, dots or dashes")
    return text


def clean_fields(sheet: str, raw: dict, *, partial: bool) -> dict[str, str]:
    """partial=True checks only the columns given, for editing an existing row."""
    columns = {column.name: column for column in SHEETS[sheet]}
    unknown = [name for name in raw if name not in columns]
    if unknown:
        raise Invalid(f"Unknown column: {str(unknown[0])[:60]}")
    names = raw if partial else columns
    problems, clean = [], {}
    for name in names:
        try:
            clean[name] = clean_value(columns[name], raw.get(name))
        except Invalid as problem:
            problems.append(str(problem))
    if problems:
        raise Invalid(". ".join(problems))
    return clean

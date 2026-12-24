"""What the website may ask for. Who you are always comes from the session cookie, never from the request."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import re
import secrets
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from ipaddress import ip_address, ip_network

from . import mq, search
from .parse import ID, SKIP, UNITS, simple, split_unit, unit_factor
from .sheet import SHEETS, Invalid
from .store import KEEP_SECONDS, Conflict, NotFound, Store, now

COOKIE = "__Host-lab"
LABS_PER_DAY, LABS_PER_NETWORK, FILES_PER_LAB = 1000, 60, 15
STUCK_AFTER = timedelta(minutes=4)
MAX_BYTES = 1_000_000
COLUMNS = [ID, *(column.name for column in SHEETS["samples"])]
CHOICES = {column.name: column.choices for column in SHEETS["samples"] if column.type == "CHOICE"}


class Refused(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def practice_rows() -> list[dict]:
    """Twelve made up samples, different for every visitor."""
    animals = ["Mouse", "Rat", "Rabbit", "Zebrafish", "Pig"]
    parts = ["liver", "kidney", "heart", "lung", "spleen", "brain"]
    first = random.randint(100, 800)
    names = random.sample([f"{a} {p}" for a in animals for p in parts], 12)
    today = datetime.now(UTC).date()
    return [
        {
            "rowId": f"S-{first + i}",
            "fields": {
                "Name": name,
                "Type": random.choice(CHOICES["Type"]),
                "Status": random.choice(["Received", "Received", "Received", "Accepted"]),
                "Amount mL": str(Decimal(random.randint(2, 20)) / 2),
                "Concentration mg/mL": "",
                "Freezer": f"{random.choice('ABC')}{random.randint(1, 4)}",
                "Collected": (today - timedelta(days=random.randint(2, 20))).isoformat(),
            },
        }
        for i, name in enumerate(names)
    ]


def _token(event: dict) -> str | None:
    for cookie in event.get("cookies") or []:
        name, _, value = cookie.partition("=")
        if name.strip() == COOKIE and re.fullmatch(r"[\w-]{43}", value):
            return value
    return None


def _network(event: dict) -> str:
    """CloudFront adds the visitor's real address, then API Gateway adds CloudFront's. Anything before is made up."""
    chain = [part.strip() for part in event["headers"].get("x-forwarded-for", "").split(",")]
    address = ip_address(chain[-2] if len(chain) > 1 else chain[0])
    return _hash(str(ip_network((address, 64 if address.version == 6 else 32), strict=False)))[:16]


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _text(value: object, limit: int, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Invalid(f"{what} is missing")
    return " ".join(value.split())[:limit]


def _answer(status: int, body: dict, cookie: str | None = None) -> dict:
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json", "cache-control": "no-store"},
        "body": json.dumps(body, default=lambda v: int(v) if v == int(v) else float(v)),
        **({"cookies": [cookie]} if cookie else {}),
    }


def _cookie(token: str, seconds: int) -> str:
    return f"{COOKIE}={token}; Path=/; Max-Age={seconds}; HttpOnly; Secure; SameSite=Strict"


def handle(event: dict, store: Store, s3) -> dict:
    method, path = event["requestContext"]["http"]["method"], event["rawPath"]
    try:
        # Without this, anyone could skip CloudFront and lie about their address.
        if not secrets.compare_digest(event["headers"].get("x-from-site", ""), os.environ["SITE_SECRET"]):
            raise Refused(403, "Please use the website")
        body = {}
        if method == "POST":
            # Another website can't send this header without permission, which we never give.
            if event["headers"].get("x-lab") != "1":
                raise Refused(403, "This request didn't come from the site")
            raw = event.get("body") or "{}"
            body = json.loads(base64.b64decode(raw) if event.get("isBase64Encoded") else raw)
            if not isinstance(body, dict):
                raise Invalid("That request isn't valid")
        if (method, path) == ("POST", "/api/start"):
            name = _text(body.get("name"), 40, "Your name")
            if not store.use(f"labs#{_network(event)}", LABS_PER_NETWORK) or not store.use(
                "labs", LABS_PER_DAY
            ):
                raise Refused(429, "Too many new labs today. Please try again tomorrow")
            token = secrets.token_urlsafe(32)
            store.start(_hash(token), name, practice_rows())
            return _answer(200, {"ok": True}, _cookie(token, KEEP_SECONDS))
        token = _token(event)
        me = store.session(_hash(token)) if token else None
        if me is None:
            raise Refused(401, "Please start again")
        if (method, path) == ("POST", "/api/leave"):
            store.end(_hash(token))
            return _answer(200, {"ok": True}, _cookie("", 0))
        for (wanted, pattern), do in ROUTES.items():
            if method == wanted and (found := re.fullmatch(pattern, path)):
                return _answer(
                    200, do(store, s3, me, body, event.get("queryStringParameters") or {}, *found.groups())
                )
        raise Refused(404, "Not found")
    except Refused as error:
        return _answer(error.status, {"error": str(error)})
    except (Invalid, json.JSONDecodeError, UnicodeDecodeError) as error:
        return _answer(
            422, {"error": str(error) if isinstance(error, Invalid) else "That request isn't valid"}
        )
    except NotFound as error:
        return _answer(404, {"error": str(error)})
    except Conflict as error:
        return _answer(409, {"error": str(error)})
    except Exception as error:  # noqa: BLE001 - the visitor gets a plain message, the log gets the reason
        print(json.dumps({"event": "api_failed", "path": path, "error": repr(error)[:1000]}))
        return _answer(500, {"error": "Something broke on our side. Please try again"})


def _show_import(item: dict) -> dict:
    show = (
        "id",
        "name",
        "status",
        "startedAt",
        "machine",
        "askColumns",
        "askWords",
        "ai",
        "problem",
        "problems",
    )
    shown = {k: item[k] for k in (*show, "suggested", "unchanged", "learned", "readAt") if k in item}
    since = item.get("readingSince") or item.get("startedAt")
    if (
        item["status"] == "reading"
        and since
        and datetime.now(UTC) - datetime.fromisoformat(since) > STUCK_AFTER
    ):
        problem = (
            "This file didn't arrive, or took too long to read. Nothing was changed. Please try it again"
        )
        shown |= {"status": "refused", "problem": problem}
    return shown


def _state(store, _s3, me, _body, _query):
    lab = me["lab"]
    with ThreadPoolExecutor(4) as pool:
        jobs = [
            pool.submit(store.rows, lab, "samples"),
            pool.submit(store.changes, lab),
            pool.submit(store.imports, lab),
            pool.submit(store.machines, lab),
        ]
        rows, changes, imports, machines = (job.result() for job in jobs)
    waiting = store.waiting(lab, changes=changes)
    decided = Counter((change["source"], change["status"]) for change in changes)
    return {
        "name": me["name"],
        "columns": COLUMNS,
        "choices": CHOICES,
        "rows": [
            {k: row[k] for k in ("rowId", "fields", "version", "changedBy", "changedAt")} for row in rows
        ],
        "waiting": waiting,
        "units": {column: list(units) for column, units in UNITS.items()},
        "imports": [
            _show_import(item)
            | {what: decided[f"import:{item['id']}", what] for what in ("approved", "declined")}
            for item in imports
            if not item.get("dismissed")
        ],
        "machines": [
            {
                "id": m["id"],
                "name": m["name"],
                "columns": m["columns"],
                "units": m.get("units", {}),
                "words": m["words"],
            }
            for m in machines
        ],
    }


def _upload(store, s3, me, body, _query):
    """Hands out a form that lets the browser put one file straight into S3."""
    name = re.sub(r"[^\w .()-]", "_", _text(body.get("name"), 100, "The file name"))
    if not store.use(f"files#{me['lab']}", FILES_PER_LAB):
        raise Refused(429, f"That's {FILES_PER_LAB} files today, which is the limit")
    import_id = uuid.uuid4().hex[:16]
    key = f"uploads/{me['lab']}/{import_id}/{name}"
    form = s3.generate_presigned_post(
        os.environ["BUCKET"], key, Conditions=[["content-length-range", 1, MAX_BYTES]], ExpiresIn=60
    )
    store.save_import(me["lab"], import_id, name=name, status="reading", startedAt=now())
    return {"id": import_id, "form": form}


def _get_import(store, me, import_id):
    found = store.import_(me["lab"], import_id)
    if found is None:
        raise NotFound("That file doesn't exist")
    return found


def _answers(store, _s3, me, body, _query, import_id):
    """Saves the answers for this machine, then has the file read again."""
    item = _get_import(store, me, import_id)
    if item["status"] != "questions":
        raise Conflict("These questions were already answered")
    columns, words = body.get("columns"), body.get("words")
    if not isinstance(columns, dict) or not isinstance(words, list):
        raise Invalid("That request isn't valid")
    units = body.get("units") or {}
    if not isinstance(units, dict):
        raise Invalid("That request isn't valid")
    learned_columns: dict[str, str] = {}
    learned_units: dict[str, str] = {}
    for question in item["askColumns"]:
        header = question["header"]
        column = columns.get(header)
        if column != SKIP and column not in COLUMNS:
            raise Invalid(f"Choose what '{header}' means")
        unit_factor(header, column, units.get(header))
        if column in UNITS and split_unit(header)[1] is None:
            learned_units[simple(header)] = units[header]
        learned_columns[simple(header)] = column
    chosen = [column for column in learned_columns.values() if column] + item.get("known", [])
    if len(chosen) != len(set(chosen)):
        twice = next(column for column in chosen if chosen.count(column) > 1)
        raise Invalid(f"Two columns can't both be {twice}")
    if ID not in chosen:
        raise Invalid(
            "One of the columns has to be the Sample ID. Otherwise we can't tell which sample a line is about"
        )
    given = {(w.get("column"), w.get("word")): w.get("choice") for w in words if isinstance(w, dict)}
    learned_words: dict[str, dict[str, str]] = {}
    for question in item["askWords"]:
        column, word = question["column"], question["word"]
        choice = given.get((column, word))
        if choice is None:
            # The person changed what the column means, so its words no longer need an answer.
            asked = [q for q in item["askColumns"] if q.get("guess") == column]
            if asked and learned_columns[simple(asked[0]["header"])] != column:
                continue
        if choice != SKIP and choice not in CHOICES[column]:
            raise Invalid(f"Choose what '{word}' means")
        learned_words.setdefault(column, {})[simple(word)] = choice
    store.teach(
        me["lab"], item["fingerprint"], name=item.get("machine") or item["name"],
        columns=learned_columns, units=learned_units, words=learned_words, by=me["name"],
    )  # fmt: skip
    store.save_import(me["lab"], import_id, status="reading", readingSince=now())
    try:
        mq.send("files", [{"key": item["key"]}])
    except Exception:
        store.save_import(me["lab"], import_id, status="questions")
        raise
    return {"ok": True}


def _choose(store, _s3, me, body, _query, import_id):
    """A person settles one problem in a file. Their choice becomes a normal suggestion, waiting for approval."""
    item = _get_import(store, me, import_id)
    line, chosen = body.get("line"), body.get("choose")
    if type(line) is not int or type(chosen) is not int:
        raise Invalid("That request isn't valid")
    found = [(i, p) for i, p in enumerate(item.get("problems", [])) if p["line"] == line and p.get("options")]
    if not found:
        raise NotFound("That line doesn't exist")
    at, problem = found[0]
    if "chosen" in problem:
        raise Conflict("You already chose for this one")
    result = "left out"
    if chosen:
        option = next((o for o in problem["options"] if o["line"] == chosen), None)
        if option is None:
            raise NotFound("That line doesn't exist")
        change = store.propose(
            me["lab"], "samples", problem["rowId"], option["fields"], line=chosen, at=item["readAt"],
            by=item.get("machine") or item["name"], source=f"import:{import_id}",
            key=f"{me['lab']}|{import_id}|{problem['rowId']}",
        )  # fmt: skip
        result = "suggested" if change else "unchanged"
        # Two windows can choose at once. The first suggestion stands, so note the line it really came from.
        chosen = int(change["line"]) if change else chosen
    store.settle(me["lab"], import_id, at, chosen)
    return {"result": result}


def _dismiss(store, _s3, me, _body, _query, import_id):
    _get_import(store, me, import_id)
    store.save_import(me["lab"], import_id, dismissed=True)
    return {"ok": True}


def _decide(store, _s3, me, body, _query):
    items, approve = body.get("items"), body.get("approve")
    if not isinstance(items, list) or not 1 <= len(items) <= 100 or not isinstance(approve, bool):
        raise Invalid("That request isn't valid")
    wanted = {}
    for item in items:
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("id"), str)
            or type(item.get("seen")) is not int
        ):
            raise Invalid("That request isn't valid")
        wanted[item["id"]] = item["seen"]

    def one(pair):
        try:
            store.decide(me["lab"], pair[0], approve=approve, by=me["name"], seen=pair[1])
            return None
        except (Conflict, NotFound) as error:
            return {"id": pair[0], "error": str(error)}

    with ThreadPoolExecutor(8) as pool:
        blocked = [result for result in pool.map(one, wanted.items()) if result]
    return {"done": len(wanted) - len(blocked), "blocked": blocked}


def _search(_store, _s3, me, _body, query):
    words = " ".join((query.get("q") or "").split())[:100]
    return {"rowIds": [row["rowId"] for row in search.find(me["lab"], words, 100)] if words else []}


def _forget(store, _s3, me, _body, _query, fingerprint):
    store.forget(me["lab"], fingerprint)
    return {"ok": True}


ROUTES = {
    ("GET", r"/api/state"): _state,
    ("GET", r"/api/search"): _search,
    ("POST", r"/api/files"): _upload,
    ("POST", r"/api/files/([0-9a-f]{16})/answers"): _answers,
    ("POST", r"/api/files/([0-9a-f]{16})/choose"): _choose,
    ("POST", r"/api/files/([0-9a-f]{16})/dismiss"): _dismiss,
    ("POST", r"/api/changes"): _decide,
    ("POST", r"/api/machines/([0-9a-f]{24})/forget"): _forget,
}

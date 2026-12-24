"""What each Lambda runs.

upload lands in S3 -> on_upload -> RabbitMQ "files" -> on_files -> questions or suggestions in DynamoDB
a person answers the questions -> api -> RabbitMQ "files" -> on_files reads the file again, now knowing more
approved row changes in DynamoDB -> on_row -> RabbitMQ "index" -> on_index -> OpenSearch
"""

from __future__ import annotations

import base64
import json
import os
from concurrent.futures import ThreadPoolExecutor
from functools import cache, partial
from urllib.parse import unquote_plus

import boto3
from boto3.dynamodb.types import TypeDeserializer
from lab import ai, mq, search
from lab.api import handle
from lab.parse import make_plan, read_rows, read_table, simple, split_unit
from lab.sheet import SHEETS, Invalid
from lab.store import Store, now

MAX_BYTES = 1_000_000
AI_PER_LAB, AI_PER_DAY = 12, 300
CHOICES = {column.name for column in SHEETS["samples"] if column.type == "CHOICE"}
store = cache(Store)
s3 = cache(lambda: boto3.client("s3"))


def say(event: str, **values) -> None:
    print(json.dumps({"event": event, **values}))


def set_up(_event, _context):
    mq.set_up()
    search.set_up()
    return {"ok": True}


def on_upload(event, _context):
    messages = [
        {
            "key": unquote_plus(record["s3"]["object"]["key"]),
            "version": record["s3"]["object"].get("versionId"),
        }
        for record in event["Records"]
    ]
    mq.send("files", messages)
    say("upload_queued", count=len(messages))


def _messages(event) -> list[dict]:
    return [
        json.loads(base64.b64decode(m["data"]))
        for queue in event["rmqMessagesByQueue"].values()
        for m in queue
    ]


def on_files(event, _context):
    mq.work("files", _messages(event), lambda m: read_file(m["key"], m.get("version")), give_up=file_failed)


def _parts(key: str) -> tuple[str, str, str]:
    _, lab, import_id, name = key.split("/", 3)  # uploads/<lab>/<import id>/<file name>
    return lab, import_id, name


def file_failed(message: dict) -> None:
    lab, import_id, name = _parts(message["key"])
    problem = "Something broke on our side while reading this file. Nothing was changed. Please try it again"
    store().save_import(lab, import_id, name=name, status="refused", problem=problem)


def read_file(key: str, version: str | None = None) -> None:
    lab, import_id, name = _parts(key)
    known = store().import_(lab, import_id) or {}
    if known.get("status", "reading") != "reading":
        return  # the same message arrived twice
    save = partial(store().save_import, lab, import_id, name=name, key=key)
    answer = s3().get_object(
        Bucket=os.environ["BUCKET"], Key=key, **({"VersionId": version} if version else {})
    )
    try:
        if answer["ContentLength"] > MAX_BYTES:
            raise Invalid("This file is larger than 1 MB")
        table = read_table(answer["Body"].read())
        plan = make_plan(table, store().machine(lab, table.fingerprint))
        if plan.ask_columns or plan.ask_words:
            save(
                status="questions",
                machine=table.machine,
                fingerprint=table.fingerprint,
                **questions(lab, table, plan),
            )
            say(
                "file_has_questions",
                importId=import_id,
                columns=len(plan.ask_columns),
                words=len(plan.ask_words),
            )
            return
        rows, problems = read_rows(table, plan)
    except Invalid as problem:
        # Trying again can't help, so tell the person instead of failing the message.
        save(status="refused", problem=str(problem))
        say("file_refused", importId=import_id)
        return

    read_at = now()  # one time for the whole file, so its lines stay in order

    def suggest(row: dict) -> str | None:
        try:
            change = store().propose(
                lab, "samples", row["rowId"], row["fields"], line=row["line"], at=read_at,
                by=table.machine or name, source=f"import:{import_id}", key=f"{lab}|{import_id}|{row['rowId']}",
            )  # fmt: skip
            return "suggested" if change else "unchanged"
        except Invalid as problem:
            problems.append(
                {
                    "line": row["line"],
                    "rowId": row["rowId"],
                    "problem": f"New sample, but it can't be added: {problem}",
                }
            )
            return None

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(suggest, rows))
    counts = {what: results.count(what) for what in ("suggested", "unchanged")}
    problems.sort(key=lambda p: p["line"])
    save(
        status="read", machine=table.machine, fingerprint=table.fingerprint, problems=problems,
        learned=plan.learned, readAt=now(), **counts,
    )  # fmt: skip
    say("file_read", importId=import_id, learned=plan.learned, problems=len(problems), **counts)


def questions(lab: str, table, plan) -> dict:
    """Everything we aren't sure about, each with the AI's suggestion if it has one."""
    said, status = {"columns": {}, "words": {}}, "used"
    if store().use(f"ai#{lab}", AI_PER_LAB) and store().use("ai", AI_PER_DAY):
        try:
            said = ai.suggest(
                table, plan.ask_columns, plan.ask_words, {c for c in plan.columns.values() if c}
            )
        except Exception as error:  # noqa: BLE001 - a person can answer without the AI
            status = "down"
            say("ai_failed", error=repr(error)[:300])
    else:
        status = "limit"
    columns = []
    for header in plan.ask_columns:
        guess, why = said["columns"].get(header, (None, ""))
        columns.append(
            {"header": header, "examples": table.values(header)[:3], "guess": guess, "why": why}
            | {"unit": split_unit(header)[1]}
        )
    # If the AI thinks a new column holds one of our lists, ask about its words now too, not in a second round.
    pairs = list(plan.ask_words)
    for header, (column, _) in said["columns"].items():
        if column in CHOICES:
            memory = {"columns": {simple(header): column}, "words": {}}
            pairs += [pair for pair in make_plan(table, memory).ask_words if pair[0] == column]
    words = []
    for column, word in pairs:
        words.append({"column": column, "word": word, "guess": said["words"].get((column, simple(word)))})
    return {
        "known": sorted({c for c in plan.columns.values() if c}),
        "askColumns": columns,
        "askWords": words,
        "ai": status,
    }


def on_row(event, _context):
    """The stream retries until this succeeds, so an approved change can't be missing from search for good."""
    read = TypeDeserializer().deserialize
    messages = []
    for record in event["Records"]:
        if record["eventName"] == "REMOVE":  # the practice lab expired
            pk, sk = (record["dynamodb"]["Keys"][k]["S"] for k in ("pk", "sk"))
            _, lab, _, sheet = pk.split("#")
            messages.append({"lab": lab, "sheet": sheet, "rowId": sk.removeprefix("ROW#"), "removed": True})
            continue
        row = {k: read(v) for k, v in record["dynamodb"]["NewImage"].items()}
        messages.append(
            {k: row[k] for k in ("lab", "sheet", "rowId", "fields")} | {"version": int(row["version"])}
        )
    mq.send("index", messages)
    say("rows_queued", count=len(messages))


def on_index(event, _context):
    mq.work(
        "index", _messages(event), lambda row: (search.remove if row.get("removed") else search.save)(row)
    )


def sweep(_event, _context):
    """Every 10 minutes. Saving to search twice is harmless, so search always catches up after an outage."""
    if moved := mq.try_failed_again("index"):
        say("search_retried", count=moved)


def api(event, _context):
    return handle(event, store(), s3())

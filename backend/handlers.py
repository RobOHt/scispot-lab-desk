"""What each Lambda runs.

  upload lands in S3 -> on_upload -> RabbitMQ "files" -> on_files -> suggestions in DynamoDB
  approved row changes in DynamoDB -> on_row -> RabbitMQ "index" -> on_index -> OpenSearch
"""

from __future__ import annotations

import base64
import json
import os
from functools import cache
from urllib.parse import unquote_plus

import boto3
from boto3.dynamodb.types import TypeDeserializer
from lab import mq, search
from lab.parse import parse
from lab.sheet import Invalid
from lab.store import Store

MAX_BYTES = 1_000_000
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
        {"key": unquote_plus(record["s3"]["object"]["key"]), "version": record["s3"]["object"].get("versionId")}
        for record in event["Records"]
    ]
    mq.send("files", messages)
    say("upload_queued", count=len(messages))


def _messages(event) -> list[dict]:
    return [json.loads(base64.b64decode(m["data"])) for queue in event["rmqMessagesByQueue"].values() for m in queue]


def on_files(event, _context):
    mq.work("files", _messages(event), lambda m: read_file(m["key"], m.get("version")))


def read_file(key: str, version: str | None = None) -> None:
    _, lab, import_id, name = key.split("/", 3)  # uploads/<lab>/<import id>/<file name>
    which = {"Bucket": os.environ["BUCKET"], "Key": key, **({"VersionId": version} if version else {})}
    answer = s3().get_object(**which)
    try:
        if answer["ContentLength"] > MAX_BYTES:
            raise Invalid("This file is larger than 1 MB")
        rows, problems = parse(answer["Body"].read())
    except Invalid as problem:
        # Trying again can't help, so tell the person instead of failing the message.
        store().save_import(lab, import_id, name=name, status="refused", problem=str(problem))
        say("file_refused", importId=import_id)
        return
    suggested = unchanged = 0
    for row in rows:
        try:
            change = store().propose(
                lab, "samples", row["rowId"], row["fields"],
                by=f"File: {name}", source=f"import:{import_id}", key=f"{lab}|{import_id}|{row['rowId']}",
            )  # fmt: skip
            suggested, unchanged = (suggested + 1, unchanged) if change else (suggested, unchanged + 1)
        except Invalid as problem:
            problems.append({"line": row["line"], "problem": str(problem)})
    problems.sort(key=lambda p: p["line"])
    store().save_import(
        lab, import_id, name=name, status="read", suggested=suggested, unchanged=unchanged, problems=problems
    )
    say("file_read", importId=import_id, suggested=suggested, problems=len(problems))


def on_row(event, _context):
    """The stream retries until this succeeds, so an approved change can't be missing from search for good."""
    read = TypeDeserializer().deserialize
    messages = []
    for record in event["Records"]:
        row = {k: read(v) for k, v in record["dynamodb"]["NewImage"].items()}
        messages.append({k: row[k] for k in ("lab", "sheet", "rowId", "fields")} | {"version": int(row["version"])})
    mq.send("index", messages)
    say("rows_queued", count=len(messages))


def on_index(event, _context):
    mq.work("index", _messages(event), search.save)

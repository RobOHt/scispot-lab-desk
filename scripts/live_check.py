"""Sends real files through the running AWS services and checks what comes out. Cleans up after itself.

AWS_PROFILE=labdesk AWS_REGION=us-east-1 uv run python scripts/live_check.py
"""

import json
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "backend"))
out = json.loads(subprocess.check_output(["tofu", "output", "-json"], cwd=ROOT / "infra"))
for name, key in {
    "TABLE": "table",
    "MQ_URL": "mq_url",
    "MQ_SECRET": "mq_secret",
    "SEARCH_URL": "search_url",
}.items():
    os.environ[name] = out[key]["value"]
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
BUCKET = out["bucket"]["value"]

from lab import mq, search
from lab.store import Conflict, Store

lab = f"check-{uuid.uuid4().hex[:8]}"
store, s3, failed = Store(), boto3.client("s3"), []


def check(what, ok, detail=""):
    print("PASS" if ok else "FAIL", what, detail)
    if not ok:
        failed.append(what)


def wait(get, seconds=60):
    start = time.time()
    while time.time() - start < seconds:
        if found := get():
            return found, f"({time.time() - start:.1f}s)"
        time.sleep(0.4)
    return None, f"(gave up after {seconds}s)"


def upload(name, body):
    import_id = uuid.uuid4().hex[:8]
    s3.put_object(Bucket=BUCKET, Key=f"uploads/{lab}/{import_id}/{name}", Body=body)
    return import_id


def approve(change):
    try:
        return Store().decide(lab, change["id"], approve=True, by="check", seen=0)["status"]
    except Conflict:
        return "blocked"


machine = b"""Instrument: QX-200
Sample ID,Sample Name,Type,Status,Conc (mg/mL)
CK-1,Mouse liver,blood,accepted,1.5e-4
CK-2,Mouse kidney,plasma,accepted,banana
CK-3,Rat heart,serum,received,0.5
"""
try:
    first = upload("run 1 (final).csv", machine)
    done, took = wait(lambda: store.import_(lab, first))
    check("a file is read", bool(done) and done["suggested"] == 2 and len(done["problems"]) == 1, took)
    changes = {c["rowId"]: c for c in store.changes(lab)}
    check("nothing is saved before approval", store.rows(lab, "samples") == [])
    check("1.5e-4 became 0.00015", changes["CK-1"]["after"]["Concentration mg/mL"] == "0.00015")

    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(lambda _: approve(changes["CK-1"]), range(8)))
    check(
        "8 approvals at once, one wins",
        answers.count("approved") == 1 and answers.count("blocked") == 7,
        answers,
    )
    check("the row was saved once", store.row(lab, "samples", "CK-1")["version"] == 1)
    found, took = wait(lambda: search.find(lab, "mouse"))
    check("search finds the approved row only", bool(found) and [r["rowId"] for r in found] == ["CK-1"], took)

    bad = upload("notes.txt", b"nothing useful")
    done, took = wait(lambda: store.import_(lab, bad))
    check("a useless file is refused with a reason", bool(done) and done["status"] == "refused", took)

    odd = b"Specimen No.,Label,Mtx,Verdict,Vol (uL),Oper\nOD-1,Cow heart,BLD,fine,250,Kim\n"
    strange = upload("odd.csv", odd)
    done, took = wait(lambda: (i := store.import_(lab, strange)) and i.get("status") == "questions" and i)
    guesses = {q["header"]: q["guess"] for q in done["askColumns"]} if done else {}
    right = {
        "Specimen No.": "Sample ID",
        "Label": "Name",
        "Mtx": "Type",
        "Verdict": "Status",
        "Vol (uL)": "Amount mL",
    }
    right.pop("Vol (uL)") if guesses.get("Vol (uL)") is None else None
    check(
        "the AI explains odd names",
        done and all(guesses[h] == c for h, c in right.items()),
        f"{took} {guesses}",
    )

    many = b"Sample ID,Name,Type,Status\n" + b"".join(
        b"BK-%d,Tube %d,Blood,Received\n" % (i, i) for i in range(300)
    )
    big = upload("big.csv", many)
    done, took = wait(lambda: store.import_(lab, big))
    check("a 300 row file is read", bool(done) and done["suggested"] == 300, took)

    left, _ = wait(lambda: sum((counts := mq.waiting()).values()) == 0 and counts)
    check("no message is stuck", bool(left), left or mq.waiting())
finally:
    table = store.table
    with table.batch_writer() as batch:
        for pk in ("SHEET#samples", "CHANGES", "LOG", "IMPORTS", "MACHINES"):
            for item in store._all(f"LAB#{lab}#{pk}", "", 5000):
                batch.delete_item(Key={"pk": item["pk"], "sk": item["sk"]})
    search._call("POST", f"{search.INDEX}/_delete_by_query?refresh=true", {"query": {"term": {"lab": lab}}})

print("all good" if not failed else f"{len(failed)} failed")
sys.exit(bool(failed))

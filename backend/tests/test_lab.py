import base64
import json
import random
import threading

import boto3
import handlers
import pytest
from lab.parse import parse
from lab.sheet import Invalid, clean_fields, plain_number
from lab.store import Conflict, NotFound, Store
from moto import mock_aws

GOOD = {"Name": "Tube 1", "Type": "Blood", "Status": "Received"}


@pytest.fixture
def store(monkeypatch):
    for key, value in {
        "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test", "AWS_DEFAULT_REGION": "us-east-1",
        "TABLE": "lab", "BUCKET": "files",
    }.items():  # fmt: skip
        monkeypatch.setenv(key, value)
    handlers.store.cache_clear()
    handlers.s3.cache_clear()
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="lab",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in ("pk", "sk")],
        )
        boto3.client("s3").create_bucket(Bucket="files")
        yield Store()


def add(store, row_id="S-1", **fields):
    change = store.propose("a", "samples", row_id, {**GOOD, **fields}, by="Robin", source="hand")
    return store.decide("a", change["id"], approve=True, by="Robin")


@pytest.mark.parametrize(
    "raw,want",
    [("1.5e-4", "0.00015"), ("1E3", "1000"), ("0.10", "0.1"), ("100", "100"), ("0", "0"), ("0e-9", "0"), ("0.1", "0.1")],
)
def test_numbers_become_plain(raw, want):
    assert plain_number(raw) == want


@pytest.mark.parametrize("raw", ["NaN", "inf", "-1", "banana", "1,5", "1e99", "1e-99", "0x10"])
def test_bad_numbers_are_refused(raw):
    with pytest.raises(Invalid):
        plain_number(raw)


def test_unknown_columns_and_choices_are_refused():
    with pytest.raises(Invalid, match="Unknown column"):
        clean_fields("samples", {**GOOD, "Colour": "red"}, partial=False)
    with pytest.raises(Invalid, match="must be one of"):
        clean_fields("samples", {"Status": "Fine"}, partial=True)


def test_a_suggestion_changes_nothing_until_approved(store):
    change = store.propose("a", "samples", "S-1", GOOD, by="AI", source="chat")
    assert store.rows("a", "samples") == []
    store.decide("a", change["id"], approve=True, by="Robin")
    assert store.row("a", "samples", "S-1")["version"] == 1
    assert [(e["what"], e["by"], e["suggestedBy"]) for e in store.log("a")] == [("approved", "Robin", "AI")]


def test_declining_leaves_the_row_alone(store):
    add(store)
    change = store.propose("a", "samples", "S-1", {"Status": "Rejected"}, by="AI", source="chat")
    store.decide("a", change["id"], approve=False, by="Robin")
    assert store.row("a", "samples", "S-1")["fields"]["Status"] == "Received"


def test_a_stale_suggestion_is_blocked(store):
    add(store)
    first = store.propose("a", "samples", "S-1", {"Status": "Rejected"}, by="AI", source="chat")
    second = store.propose("a", "samples", "S-1", {"Status": "Accepted"}, by="Sam", source="hand")
    store.decide("a", second["id"], approve=True, by="Robin")
    with pytest.raises(Conflict, match="changed after"):
        store.decide("a", first["id"], approve=True, by="Robin")
    assert store.row("a", "samples", "S-1")["fields"]["Status"] == "Accepted"
    assert store.change("a", first["id"])["status"] == "pending"


def test_deciding_twice_is_blocked(store):
    change = store.propose("a", "samples", "S-1", GOOD, by="AI", source="chat")
    store.decide("a", change["id"], approve=True, by="Robin")
    with pytest.raises(Conflict, match="Already approved by Robin"):
        store.decide("a", change["id"], approve=False, by="Sam")


@pytest.mark.parametrize("paused_at", ["change", "row"])
def test_someone_else_decides_in_the_middle(store, paused_at, monkeypatch):
    """Pause one approval after it has read, let another finish, then let the first one go on."""
    change = store.propose("a", "samples", "S-1", GOOD, by="AI", source="chat")
    slow, real = Store(), getattr(Store, paused_at)

    def pause(self, *args):
        found = real(self, *args)
        monkeypatch.setattr(slow, paused_at, lambda *a: found, raising=False)
        store.decide("a", change["id"], approve=True, by="Sam")
        return found

    monkeypatch.setattr(slow, paused_at, pause.__get__(slow), raising=False)
    with pytest.raises(Conflict):
        slow.decide("a", change["id"], approve=True, by="Robin")
    assert store.row("a", "samples", "S-1")["version"] == 1
    assert len(store.log("a")) == 1


def test_another_lab_sees_nothing(store):
    change = store.propose("a", "samples", "S-1", GOOD, by="AI", source="chat")
    with pytest.raises(NotFound):
        store.decide("b", change["id"], approve=True, by="Eve")
    assert store.rows("b", "samples") == [] and store.changes("b") == []


def test_random_decisions_keep_versions_and_log_in_step(store):
    pick = random.Random(7)
    add(store)
    approved, open_ids = 1, []
    for step in range(150):
        if pick.random() < 0.6 or not open_ids:
            change = store.propose("a", "samples", "S-1", {"Name": f"n{step}"}, by="AI", source="chat")
            open_ids.append(change["id"])
        else:
            try:
                yes = pick.random() < 0.7
                store.decide("a", pick.choice(open_ids), approve=yes, by="Robin")
                approved += yes
            except Conflict:
                pass
        assert store.row("a", "samples", "S-1")["version"] == approved
    assert len([e for e in store.log("a", 1000) if e["what"] == "approved"]) == approved


MACHINE = b"""Instrument: QX-200\r
Run date;2026-12-23\r
Sample ID;Sample Name;Matrix;QC Status;Conc (mg/mL);Operator\r
S-1;Tube 1;blood;accepted;1.5e-4;Kim\r
S-2;Tube 2;plasma;fine;2;Kim\r
S-3;Tube 3;Serum;Received;;Kim\r
S-1;Tube 1;blood;accepted;2;Kim\r
S-4;Tube 4\r
"""


def test_reads_a_messy_machine_file():
    rows, problems = parse(MACHINE)
    assert [row["rowId"] for row in rows] == ["S-1", "S-3"]
    assert rows[0]["fields"] == {
        "Name": "Tube 1", "Type": "Blood", "Status": "Accepted", "Concentration mg/mL": "0.00015",
    }  # fmt: skip
    assert "Concentration mg/mL" not in rows[1]["fields"]
    assert [p["line"] for p in problems] == [5, 7, 8]


def test_a_unit_we_do_not_know_is_not_guessed():
    rows, _ = parse(b"Sample ID,Name,Conc (ng/mL)\nS-1,Tube,5\n")
    assert rows[0]["fields"] == {"Name": "Tube"}


@pytest.mark.parametrize("data", [b"", b"\xff\xfe\x00", b"hello\nworld", b"Sample ID,ID,Name\n1,2,3"])
def test_unreadable_files_are_refused(data):
    with pytest.raises(Invalid):
        parse(data)


def files_event(key):
    data = base64.b64encode(json.dumps({"key": key}).encode()).decode()
    return {"rmqMessagesByQueue": {"files::/": [{"data": data}]}}


def test_the_same_file_message_twice_adds_nothing(store):
    key = "uploads/a/imp1/run.csv"
    boto3.client("s3").put_object(Bucket="files", Key=key, Body=MACHINE)
    handlers.on_files(files_event(key), None)
    handlers.on_files(files_event(key), None)
    assert len(store.changes("a")) == 2
    done = store.import_("a", "imp1")
    assert (done["status"], done["suggested"], len(done["problems"])) == ("read", 2, 3)
    assert store.rows("a", "samples") == []


def test_a_hopeless_file_is_explained_not_retried(store):
    boto3.client("s3").put_object(Bucket="files", Key="uploads/a/imp2/x.csv", Body=b"nothing here")
    handlers.on_files(files_event("uploads/a/imp2/x.csv"), None)
    assert store.import_("a", "imp2")["status"] == "refused"


def test_real_threads_only_one_approval_wins(store):
    change = store.propose("a", "samples", "S-1", GOOD, by="AI", source="chat")
    results = []

    def go():
        try:
            Store().decide("a", change["id"], approve=True, by="x")
            results.append("won")
        except Conflict:
            results.append("blocked")

    threads = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["blocked"] * 7 + ["won"]

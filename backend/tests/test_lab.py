import base64
import json
import random
import threading
from datetime import timedelta
from decimal import Decimal

import boto3
import handlers
import pytest
from lab import ai, api, mq
from lab.parse import (
    day_first,
    make_plan,
    read_date,
    read_number,
    read_rows,
    read_table,
    split_unit,
    unit_factor,
)
from lab.sheet import Invalid, clean_fields, plain_number
from lab.store import Conflict, NotFound, Store
from moto import mock_aws

GOOD = {"Name": "Tube 1", "Type": "Blood", "Status": "Received"}


@pytest.fixture
def store(monkeypatch):
    for key, value in {
        "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test", "AWS_DEFAULT_REGION": "us-east-1",
        "SITE_SECRET": "s", "TABLE": "lab", "BUCKET": "files",
    }.items():  # fmt: skip
        monkeypatch.setenv(key, value)
    handlers.store.cache_clear()
    handlers.s3.cache_clear()
    with mock_aws():
        boto3.client("dynamodb").create_table(
            TableName="lab",
            BillingMode="PAY_PER_REQUEST",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[{"AttributeName": k, "AttributeType": "S"} for k in ("pk", "sk")],
        )
        boto3.client("s3").create_bucket(Bucket="files")
        yield Store()


def add(store, row_id="S-1", **fields):
    change = store.propose("a", "samples", row_id, {**GOOD, **fields}, by="Robin", source="hand")
    return store.decide("a", change["id"], approve=True, by="Robin")


def table_of(text):
    return read_table(text.encode())


def parse(text, memory=None):
    table = table_of(text) if isinstance(text, str) else read_table(text)
    plan = make_plan(table, memory)
    assert not plan.ask_columns and not plan.ask_words, (plan.ask_columns, plan.ask_words)
    return read_rows(table, plan)


@pytest.mark.parametrize(
    "raw,want",
    [
        ("1.5e-4", "0.00015"),
        ("1E3", "1000"),
        ("0.10", "0.1"),
        ("100", "100"),
        ("0", "0"),
        ("0e-9", "0"),
        ("0.1", "0.1"),
    ],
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


def test_approving_an_old_view_is_blocked(store):
    """The person sees Received -> Rejected. Meanwhile the record becomes Accepted."""
    add(store)
    first = store.propose("a", "samples", "S-1", {"Status": "Rejected"}, by="AI", source="chat")
    second = store.propose("a", "samples", "S-1", {"Status": "Accepted"}, by="Sam", source="hand")
    store.decide("a", second["id"], approve=True, by="Robin", seen=1)
    with pytest.raises(Conflict, match="just changed"):
        store.decide("a", first["id"], approve=True, by="Robin", seen=1)
    assert store.row("a", "samples", "S-1")["fields"]["Status"] == "Accepted"
    [open_change] = store.waiting("a")
    assert (open_change["before"], open_change["seen"]) == ({"Status": "Accepted"}, 2)
    store.decide("a", first["id"], approve=True, by="Robin", seen=2)
    assert store.row("a", "samples", "S-1")["fields"]["Status"] == "Rejected"
    assert store.log("a")[0]["before"] == {"Status": "Accepted"}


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
                store.decide(
                    "a",
                    pick.choice(open_ids),
                    approve=yes,
                    by="Robin",
                    seen=pick.choice([approved] * 4 + [approved - 1]),
                )
                approved += yes
            except Conflict:
                pass
        assert store.row("a", "samples", "S-1")["version"] == approved
    assert len([e for e in store.log("a", 1000) if e["what"] == "approved"]) == approved


MACHINE = b"""Instrument: QX-200\r
Run date;2026-12-23\r
Sample ID;Sample Name;Type;Status;Conc (mg/mL);Collected\r
S-1;Tube 1;blood;accepted;1.5e-4;2026-12-01\r
S-2;Tube 2;plasma;Received;banana;\r
S-3;Tube 3;Serum;Received;n/a;\r
S-4;Tube 4;blood;accepted;2;\r
S-4;Tube 4;blood;rejected;2;\r
S-5;Tube 5\r
"""


def test_reads_a_messy_machine_file():
    table = read_table(MACHINE)
    assert table.machine == "QX-200"
    rows, problems = parse(MACHINE)
    assert [row["rowId"] for row in rows] == ["S-1", "S-3"]
    assert rows[0]["fields"] == {
        "Name": "Tube 1", "Type": "Blood", "Status": "Accepted", "Concentration mg/mL": "0.00015",
        "Collected": "2026-12-01",
    }  # fmt: skip
    assert "Concentration mg/mL" not in rows[1]["fields"]
    assert [p["line"] for p in problems] == [5, 7, 9]


@pytest.mark.parametrize("header,want", [
    ("Vol (uL)", ("Vol", "ul")), ("Vol [µL]", ("Vol", "ul")), ("vol_ul", ("vol", "ul")), ("Conc. ng/mL", ("Conc.", "ng/ml")),
    ("conc_ng_per_ml", ("conc", "ng/ml")), ("Volume", ("Volume", None)), ("Conc (cells/mL)", ("Conc", "?")),
])  # fmt: skip
def test_finds_the_unit_in_a_column_name(header, want):
    assert split_unit(header) == want


def test_units_are_converted_exactly():
    rows, _ = parse("Sample ID,Volume (uL),Conc (ng/mL)\nS-1,250,1500\nS-2,2 mL,0.1\n")
    assert rows[0]["fields"] == {"Amount mL": "0.25", "Concentration mg/mL": "0.0015"}
    assert rows[1]["fields"] == {"Amount mL": "2", "Concentration mg/mL": "0.0000001"}


def test_a_number_without_a_unit_is_a_question():
    assert make_plan(table_of("Sample ID,Volume\nS-1,250\n"), None).ask_columns == ["Volume"]


def test_a_unit_that_does_not_fit_is_refused():
    for header in ("Conc (cells/mL)", "Vol (uL)"):
        with pytest.raises(Invalid):
            unit_factor(header, "Concentration mg/mL")
    with pytest.raises(Invalid):
        read_number("5 mg/mL", "Amount mL", Decimal(1))


@pytest.mark.parametrize("raw,order,want", [
    ("2026-12-03", None, "2026-12-03"), ("20261203", None, "2026-12-03"), ("03-Dec-2026", None, "2026-12-03"),
    ("Dec 3, 2026", None, "2026-12-03"), ("03/12/2026", True, "2026-12-03"), ("12/03/2026", False, "2026-12-03"),
    ("5/5/2026", None, "2026-05-05"), ("2026-12-03 14:05:09", None, "2026-12-03"),
])  # fmt: skip
def test_dates(raw, order, want):
    assert read_date(raw, order) == want


@pytest.mark.parametrize(
    "raw,order", [("03/04/2026", None), ("31/02/2026", True), ("soon", None), ("2026-13-01", None)]
)
def test_bad_or_unclear_dates_are_refused(raw, order):
    with pytest.raises(Invalid):
        read_date(raw, order)


def test_other_dates_in_the_column_settle_the_order():
    assert day_first(["03/04/2026", "25/04/2026"]) is True
    assert day_first(["03/04/2026", "04/25/2026"]) is False
    assert day_first(["03/04/2026"]) is None
    assert day_first(["25/04/2026", "04/25/2026"]) is None


@pytest.mark.parametrize("data", [
    b"", b"\xff\xfe\x00", b"hello\nworld", b"Sample ID,sample id,Name\n1,2,3", b"1,2,3\n4,5,6", b"Sample ID,Name\n",
    b"Sample ID,Name\n" + b"S-1,x\n" * 301,
])  # fmt: skip
def test_unreadable_files_are_refused(data):
    with pytest.raises(Invalid):
        read_table(data)


def test_what_a_person_taught_is_used_for_that_machine():
    text = "Specimen,Verdict,Oper\nS-1,fine,Kim\nS-2,bad,Lee\n"
    asked = make_plan(table_of(text), None)
    assert asked.ask_columns == ["Specimen", "Verdict", "Oper"]
    memory = {
        "columns": {"specimen": "Sample ID", "verdict": "Status", "oper": ""},
        "words": {"Status": {"fine": "Accepted", "bad": ""}},
    }
    rows, problems = parse(text, memory)
    assert rows[0]["fields"] == {"Status": "Accepted"}
    assert "unclear" in problems[0]["problem"]


ODD = b"Specimen No.,Label,Matrix,Verdict,Vol (uL),Oper\nS-1,Tube 1,Blood,fine,250,Kim\n"
SAID = {
    "columns": [
        {"header": "Specimen No.", "column": "Sample ID", "why": "tube code"},
        {"header": "Label", "column": "Name", "why": "x"},
        {"header": "Matrix", "column": "Type", "why": "x"},
        {"header": "Verdict", "column": "Status", "why": "x"},
        {"header": "Vol (uL)", "column": "Concentration mg/mL", "why": "wrong unit, must be dropped"},
        {"header": "Oper", "column": None, "why": "who ran it"},
        {"header": "Invented", "column": "Freezer", "why": "not in the file"},
    ],
    "words": [{"column": "Verdict", "word": "fine", "choice": "Accepted"}],
}


@pytest.fixture
def lab(store, monkeypatch):
    """The whole path, with a stand-in for RabbitMQ and the AI."""
    monkeypatch.setattr(ai, "_ask", lambda question: SAID)
    monkeypatch.setattr(
        mq, "send", lambda queue, messages: handlers.on_files(files_event(messages[0]["key"]), None)
    )
    cookie = {}

    def call(method, path, body=None, headers=None, query=None):
        answer = handlers.api({
            "requestContext": {"http": {"method": method}}, "rawPath": path, "headers": {"x-from-site": "s", "x-forwarded-for": f"9.9.9.9, {call.ip}, 5.5.5.5", **(headers or {"x-lab": "1"})},
            "cookies": [cookie["is"]] if cookie else [], "body": json.dumps(body or {}), "queryStringParameters": query,
        }, None)  # fmt: skip
        if answer.get("cookies"):
            cookie["is"] = answer["cookies"][0].split(";")[0]
        return answer["statusCode"], json.loads(answer["body"])

    def drop(data, name="run.csv"):
        status, made = call("POST", "/api/files", {"name": name})
        assert status == 200
        boto3.client("s3").put_object(Bucket="files", Key=made["form"]["fields"]["key"], Body=data)
        handlers.on_files(files_event(made["form"]["fields"]["key"]), None)
        return made["id"]

    call.drop, call.ip = drop, "1.2.3.4"
    return call


def files_event(key):
    data = base64.b64encode(json.dumps({"key": key}).encode()).decode()
    return {"rmqMessagesByQueue": {"files::/": [{"data": data}]}}


ANSWERS = {
    "columns": {
        "Specimen No.": "Sample ID", "Label": "Name", "Matrix": "Type", "Verdict": "Status", "Vol (uL)": "Amount mL", "Oper": "",
    },
    "words": [{"column": "Status", "word": "fine", "choice": "Accepted"}],
}  # fmt: skip


def test_from_an_odd_file_to_a_saved_sample_and_no_ai_the_second_time(lab, monkeypatch):
    assert lab("GET", "/api/state")[0] == 401
    assert lab("POST", "/api/start", {"name": "Mia"})[0] == 200
    assert len(lab("GET", "/api/state")[1]["rows"]) == 12
    file_id = lab.drop(ODD)
    [item] = lab("GET", "/api/state")[1]["imports"]
    guesses = {q["header"]: q["guess"] for q in item["askColumns"]}
    assert item["status"] == "questions" and guesses["Specimen No."] == "Sample ID" and guesses["Oper"] == ""
    assert guesses["Vol (uL)"] is None  # the AI's answer didn't fit the unit
    assert item["askWords"] == [{"column": "Status", "word": "fine", "guess": "Accepted"}]
    assert lab("GET", "/api/state")[1]["waiting"] == []

    assert lab("POST", f"/api/files/{file_id}/answers", ANSWERS)[0] == 200
    state = lab("GET", "/api/state")[1]
    [change] = state["waiting"]
    assert change["after"] == {"Name": "Tube 1", "Type": "Blood", "Status": "Accepted", "Amount mL": "0.25"}
    assert len(state["rows"]) == 12
    decided = {"approve": True, "items": [{"id": change["id"], "seen": 0}]}
    assert lab("POST", "/api/changes", decided)[1] == {"done": 1, "blocked": []}
    state = lab("GET", "/api/state")[1]
    assert len(state["rows"]) == 13 and (
        state["imports"][0]["approved"],
        state["imports"][0]["declined"],
    ) == (1, 0)
    assert lab("POST", "/api/changes", decided)[1]["done"] == 0

    monkeypatch.setattr(ai, "_ask", lambda question: pytest.fail("the AI was asked again"))
    lab.drop(ODD.replace(b"S-1", b"S-2").replace(b"250", b"100"))
    state = lab("GET", "/api/state")[1]
    assert state["imports"][0]["status"] == "read" and state["imports"][0]["learned"] == 7
    assert state["waiting"][0]["after"]["Amount mL"] == "0.1"

    assert lab("POST", f"/api/machines/{state['machines'][0]['id']}/forget")[0] == 200
    assert lab("GET", "/api/state")[1]["machines"] == []


@pytest.mark.parametrize("change,problem", [
    ({"Oper": "Status"}, "can't both be"), ({"Oper": "Banana"}, "Choose what"), ({"Oper": None}, "Choose what"),
    ({"Vol (uL)": "Concentration mg/mL"}, "can't be turned"),
])  # fmt: skip
def test_bad_answers_teach_nothing(lab, change, problem):
    lab("POST", "/api/start", {"name": "Mia"})
    file_id = lab.drop(ODD)
    status, body = lab(
        "POST", f"/api/files/{file_id}/answers", {**ANSWERS, "columns": {**ANSWERS["columns"], **change}}
    )
    assert status == 422 and problem in body["error"]
    assert lab("GET", "/api/state")[1]["machines"] == []


def test_the_app_works_when_the_ai_is_down(lab, monkeypatch):
    def down(_question):
        raise TimeoutError

    monkeypatch.setattr(ai, "_ask", down)
    lab("POST", "/api/start", {"name": "Mia"})
    file_id = lab.drop(ODD)
    [item] = lab("GET", "/api/state")[1]["imports"]
    assert item["ai"] == "down" and all(q["guess"] is None for q in item["askColumns"])
    # Nobody could ask about "fine" yet, so it comes as a second question.
    assert lab("POST", f"/api/files/{file_id}/answers", {**ANSWERS, "words": []})[0] == 200
    [item] = lab("GET", "/api/state")[1]["imports"]
    assert (
        item["status"] == "questions" and item["askColumns"] == [] and item["askWords"][0]["word"] == "fine"
    )


def test_the_ai_has_a_daily_limit(lab, monkeypatch):
    monkeypatch.setattr(handlers, "AI_PER_DAY", 1)
    lab("POST", "/api/start", {"name": "Mia"})
    lab.drop(ODD.replace(b"Oper", b"Who"))
    lab.drop(ODD)
    assert sorted(item["ai"] for item in lab("GET", "/api/state")[1]["imports"]) == ["limit", "used"]


def test_a_hopeless_file_is_explained(lab):
    lab("POST", "/api/start", {"name": "Mia"})
    lab.drop(b"nothing here")
    assert lab("GET", "/api/state")[1]["imports"][0]["status"] == "refused"


def test_visitors_cannot_reach_each_other(lab):
    lab("POST", "/api/start", {"name": "Mia"})
    file_id = lab.drop(ODD)
    lab("POST", f"/api/files/{file_id}/answers", ANSWERS)
    change = lab("GET", "/api/state")[1]["waiting"][0]
    lab("POST", "/api/start", {"name": "Eve"})
    state = lab("GET", "/api/state")[1]
    assert state["waiting"] == [] and state["imports"] == [] and state["machines"] == []
    answer = lab("POST", "/api/changes", {"approve": True, "items": [{"id": change["id"], "seen": 0}]})[1]
    assert answer["done"] == 0
    assert lab("POST", f"/api/files/{file_id}/answers", ANSWERS)[0] == 404


def test_requests_from_other_websites_are_refused(lab):
    assert lab("POST", "/api/start", {"name": "Mia"}, headers={"content-type": "text/plain"})[0] == 403


def test_leaving_ends_the_session(lab):
    lab("POST", "/api/start", {"name": "Mia"})
    lab("POST", "/api/leave")
    assert lab("GET", "/api/state")[0] == 401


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


# Everything below was found by a reviewer trying to break it.


@pytest.mark.parametrize("header", [
    "Conc pg/uL/min", "Conc mM", "Concentration nM", "conc (%)", "Conc cells/uL", "Conc [mg/mL] or ug/mL", "conc_ppm",
])  # fmt: skip
def test_an_unknown_unit_is_never_read_as_ours(header):
    assert split_unit(header)[1] == "?"
    with pytest.raises(Invalid):
        unit_factor(header, "Concentration mg/mL")


def test_units_are_found_anywhere_in_the_name():
    assert unit_factor("uL Volume", "Amount mL") == Decimal("0.001")
    assert unit_factor("Volume [uL] corrected", "Amount mL") == Decimal("0.001")
    assert (
        read_number("500", "Concentration mg/mL", unit_factor("Conc pg/mL", "Concentration mg/mL"))
        == "0.0000005"
    )
    with pytest.raises(Invalid, match="Choose the unit"):
        unit_factor("Volume", "Amount mL")


def test_a_missing_unit_is_asked_and_remembered(lab):
    lab("POST", "/api/start", {"name": "Mia"})
    file_id = lab.drop(b"Sample ID,Name,Type,Status,Volume\nN-1,a,Blood,Received,250\n")
    answers = {"columns": {"Volume": "Amount mL"}, "words": []}
    status, body = lab("POST", f"/api/files/{file_id}/answers", answers)
    assert status == 422 and "Choose the unit" in body["error"]
    assert lab("POST", f"/api/files/{file_id}/answers", answers | {"units": {"Volume": "ul"}})[0] == 200
    assert lab("GET", "/api/state")[1]["waiting"][0]["after"]["Amount mL"] == "0.25"


def test_a_blank_never_erases_what_another_file_knew(store):
    one = store.propose("a", "samples", "N-1", {**GOOD, "Amount mL": "2.5"}, by="A", source="a")
    two = store.propose("a", "samples", "N-1", {**GOOD, "Status": "Accepted"}, by="B", source="b")
    store.decide("a", one["id"], approve=True, by="Mia")
    assert store.waiting("a")[0]["after"] == {"Status": "Accepted"}
    store.decide("a", two["id"], approve=True, by="Mia", seen=1)
    assert store.row("a", "samples", "N-1")["fields"]["Amount mL"] == "2.5"


def test_two_machines_with_the_same_columns_are_kept_apart():
    body = "\nSpecimen,Volume\nS-1,250\n"
    assert table_of("Instrument: Alpha" + body).fingerprint != table_of("Instrument: Beta" + body).fingerprint


@pytest.mark.parametrize("tail", ['S-2,b,"A2\nS-3,c,A3\nS-4,d,A4\n', 'S-2,b,"A2\nS-3,c,A3"\nS-4,d,A4\n'])
def test_an_open_quote_never_swallows_lines(tail):
    with pytest.raises(Invalid, match="quote"):
        table_of("Sample ID,Name,Freezer\nS-1,a,A1\n" + tail)


def test_common_exports_from_other_programs():
    padded = table_of("Instrument: QX,,,\nRun,7,,\nSample ID,Name,Type,Status\nS-1,a,Blood,Received\n")
    assert padded.machine == "QX" and padded.headers[0] == "Sample ID"
    old_windows = read_table("Sample ID,Name,Vol (µL)\nS-1,a,5\n".encode("cp1252"))
    assert unit_factor(old_windows.headers[2], "Amount mL") == Decimal("0.001")
    assert read_table("Sample ID,Name\nS-1,a\n".encode("utf-16")).headers == ["Sample ID", "Name"]
    assert table_of("Sample ID,Name,\nS-1,a,\nS-2,b,\n").headers == ["Sample ID", "Name"]
    assert table_of("Sample ID,Name\nS-1,a,\nS-2,b,\n").headers == ["Sample ID", "Name"]
    rows, problems = parse("Sample ID,Collected\nS-1,04/25/2026 10:00\nS-2,04/03/2026 11:00\n")
    assert problems == [] and rows[1]["fields"]["Collected"] == "2026-04-03"


@pytest.mark.parametrize("text", [
    "Sample ID,Name,Type\nS-1,a,Blood,oops\nS-2,b,Blood,oops\nS-3,c,Blood,oops\n",
    "Sample ID,Name,,Status\nS-1,a,Blood,Received\nS-2,b,Blood,Received\n",
])  # fmt: skip
def test_a_data_line_is_never_taken_for_the_names(text):
    with pytest.raises(Invalid):
        table_of(text)


def test_leaving_out_the_sample_id_teaches_nothing(lab):
    lab("POST", "/api/start", {"name": "Mia"})
    file_id = lab.drop(ODD)
    columns = {**ANSWERS["columns"], "Specimen No.": ""}
    status, body = lab("POST", f"/api/files/{file_id}/answers", {**ANSWERS, "columns": columns})
    assert status == 422 and "Sample ID" in body["error"]
    assert lab("GET", "/api/state")[1]["machines"] == []


def test_a_file_that_never_arrives_does_not_hang(lab, monkeypatch):
    lab("POST", "/api/start", {"name": "Mia"})
    lab("POST", "/api/files", {"name": "lost.csv"})
    assert lab("GET", "/api/state")[1]["imports"][0]["status"] == "reading"
    monkeypatch.setattr(api, "STUCK_AFTER", timedelta(0))
    assert "didn't arrive" in lab("GET", "/api/state")[1]["imports"][0]["problem"]


def test_more_than_500_samples_still_work(store):
    with store.table.batch_writer() as batch:
        for i in range(600):
            key = {"pk": "LAB#a#SHEET#samples", "sk": f"ROW#Z-{i}"}
            batch.put_item(Item=key | {"rowId": f"Z-{i}", "fields": GOOD, "version": 1})
    assert len(store.rows("a", "samples")) == 600
    store.propose("a", "samples", "Z-599", {"Status": "Accepted"}, by="A", source="b")
    assert store.waiting("a")[0]["seen"] == 1


def test_one_network_cannot_use_up_all_the_labs(lab):
    for _ in range(api.LABS_PER_NETWORK):
        assert lab("POST", "/api/start", {"name": "Bot"})[0] == 200
    assert lab("POST", "/api/start", {"name": "Bot"})[0] == 429
    lab.ip = "2001:db8::1"
    assert lab("POST", "/api/start", {"name": "Satya"})[0] == 200


def test_the_api_cannot_be_called_around_the_website(lab):
    assert (
        lab("POST", "/api/start", {"name": "Eve"}, headers={"x-lab": "1", "x-from-site": "guess"})[0] == 403
    )


TWICE = b"""Sample ID,Name,Type,Status,Volume (mL)
D-1,a,Blood,Accepted,2
D-2,b,Blood,Accepted,2
D-1,a,Blood,Rejected,2
D-3,c,Blood,Accepted,<LOD
D-2,b,Blood,Accepted,2.0
"""


def test_a_person_chooses_between_two_results(lab):
    lab("POST", "/api/start", {"name": "Mia"})
    file_id = lab.drop(TWICE)
    state = lab("GET", "/api/state")[1]
    # D-2 is printed twice with the same values, so there is nothing to ask.
    assert [c["rowId"] for c in state["waiting"]] == ["D-2"]
    twice, unreadable = state["imports"][0]["problems"]
    assert [(o["line"], o["fields"]["Status"]) for o in twice["options"]] == [
        (2, "Accepted"),
        (4, "Rejected"),
    ]
    assert unreadable["options"][0]["fields"] == {"Name": "c", "Type": "Blood", "Status": "Accepted"}

    choose = f"/api/files/{file_id}/choose"
    assert lab("POST", choose, {"line": 2, "choose": 3})[0] == 404
    assert lab("POST", choose, {"line": 2, "choose": 4})[1] == {"result": "suggested"}
    assert lab("POST", choose, {"line": 2, "choose": 2})[0] == 409
    assert lab("POST", choose, {"line": 5, "choose": 0})[1] == {"result": "left out"}
    state = lab("GET", "/api/state")[1]
    # Still only a suggestion. Approving is a separate step, like everything else.
    assert {c["rowId"]: c["after"]["Status"] for c in state["waiting"]} == {
        "D-1": "Rejected",
        "D-2": "Accepted",
    }
    assert len(state["rows"]) == 12
    assert [p["chosen"] for p in state["imports"][0]["problems"]] == [4, 0]


def test_two_quick_choices_save_only_the_first(store):
    store.save_import("a", "f", status="read", problems=[{"line": 2, "options": []}])
    store.settle("a", "f", 0, 4)
    with pytest.raises(Conflict):
        store.settle("a", "f", 0, 2)
    assert store.import_("a", "f")["problems"][0]["chosen"] == 4


def test_another_visitor_cannot_choose_for_you(lab):
    lab("POST", "/api/start", {"name": "Mia"})
    file_id = lab.drop(TWICE)
    lab("POST", "/api/start", {"name": "Eve"})
    assert lab("POST", f"/api/files/{file_id}/choose", {"line": 2, "choose": 4})[0] == 404

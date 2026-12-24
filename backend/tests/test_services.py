"""Against real RabbitMQ and OpenSearch on this computer. Skipped when they aren't running."""

import json
import os
import socket
import time
import urllib.request

import pika
import pytest
from lab import mq, search


def up(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


@pytest.fixture
def rabbit(monkeypatch):
    if not up(5672):
        pytest.skip("RabbitMQ isn't running")
    monkeypatch.setenv("MQ_URL", "amqp://127.0.0.1:5672")
    monkeypatch.setenv("MQ_LOGIN", json.dumps({"username": "guest", "password": "guest"}))
    mq._login.cache_clear()
    mq.set_up()
    mq.set_up()
    with mq.connect() as c:
        for q in mq.QUEUES:
            c.channel().queue_purge(q)
            c.channel().queue_purge(f"{q}.failed")
            c.channel().queue_purge(f"{q}.retry")
    yield
    mq._login.cache_clear()


def test_messages_arrive(rabbit):
    mq.send("files", [{"key": "a"}, {"key": "b"}])
    with mq.connect() as c:
        ch = c.channel()
        assert [json.loads(ch.basic_get("files", auto_ack=True)[2])["key"] for _ in range(2)] == ["a", "b"]


def test_a_message_that_keeps_failing_is_set_aside(rabbit):
    def broken(_message):
        raise RuntimeError("search is down")

    done = []
    mq.send("files", [{"key": "bad"}, {"key": "good"}])
    with mq.connect() as c:
        ch = c.channel()
        batch = [json.loads(ch.basic_get("files", auto_ack=True)[2]) for _ in range(2)]
        mq.work("files", batch, lambda m: broken(m) if m["key"] == "bad" else done.append(m["key"]))
        assert done == ["good"]
        for tries in range(1, mq.TRIES):
            message = json.loads(ch.basic_get("files.retry", auto_ack=True)[2])
            assert message["tries"] == tries
            mq.work("files", [message], broken)
        assert ch.basic_get("files.retry")[0] is None
        assert json.loads(ch.basic_get("files.failed", auto_ack=True)[2])["key"] == "bad"


def test_set_aside_messages_can_go_back_in_line(rabbit):
    mq.send("index.failed", [{"rowId": "a", "tries": 5}, {"rowId": "b", "tries": 5}])
    assert mq.try_failed_again("index") == 2
    assert mq.waiting()["index.failed"] == 0
    with mq.connect() as c:
        assert json.loads(c.channel().basic_get("index", auto_ack=True)[2]) == {"rowId": "a", "tries": 0}


def test_a_failed_message_comes_back_by_itself(rabbit):
    # Same path, but this one message carries a shorter wait than the queue's 20 seconds.
    with mq.connect() as c:
        ch = c.channel()
        ch.basic_publish("", "files.retry", b'{"key": "a"}', pika.BasicProperties(expiration="200"))
        time.sleep(1)
        assert json.loads(ch.basic_get("files", auto_ack=True)[2]) == {"key": "a"}


def test_sending_to_a_missing_queue_fails_loudly(rabbit):
    with pytest.raises(pika.exceptions.UnroutableError):
        mq.send("nowhere", [{}])


@pytest.fixture
def opensearch(monkeypatch):
    if not up(9200):
        pytest.skip("OpenSearch isn't running")
    monkeypatch.setenv("SEARCH_URL", "http://127.0.0.1:9200")
    monkeypatch.setattr(search, "INDEX", f"rows-test-{os.getpid()}")
    search.set_up()
    search.set_up()
    yield
    search._call("DELETE", search.INDEX)


def test_search(opensearch):
    def row(lab, row_id, version, **fields):
        return {"lab": lab, "sheet": "samples", "rowId": row_id, "version": version, "fields": fields}

    search.save(row("a", "S-001", 2, Name="Mouse liver", Status="Rejected"))
    search.save(row("a", "S-001", 1, Name="Old name", Status="Received"))  # late message
    search.save(row("a", "S-001", 2, Name="Mouse liver", Status="Rejected"))  # same message twice
    search.save(row("b", "S-001", 1, Name="Mouse secret", Status="Rejected"))
    urllib.request.urlopen(
        urllib.request.Request(f"http://127.0.0.1:9200/{search.INDEX}/_refresh", method="POST")
    )
    found = search.find("a", "mouse")
    assert [(r["lab"], r["fields"]["Name"]) for r in found] == [("a", "Mouse liver")]
    assert search.find("a", "s-001") and search.find("a", "S-0") and search.find("a", "mosue")
    assert search.find("a", "old") == [] and search.find("a", "secret") == []

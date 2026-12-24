"""RabbitMQ. Two lines of work:

  files  a file was uploaded and needs reading
  index  a row changed and search needs to know

Each has two helpers. A failed message waits in <name>.retry for 20 seconds and then goes back in line.
After 5 tries it is put in <name>.failed for a person to look at. We count tries ourselves, because
RabbitMQ versions disagree on whether handing a message back counts as one.

Delivery is at least once, so everything that reads from here must be safe to run twice.
"""

from __future__ import annotations

import json
import os
import ssl
from functools import cache

import boto3
import pika

QUEUES = ("files", "index")
TRIES = 5
RETRY_AFTER_MS = 20_000


@cache
def _login() -> dict:
    if "MQ_LOGIN" in os.environ:  # local tests only
        return json.loads(os.environ["MQ_LOGIN"])
    secret = boto3.client("secretsmanager").get_secret_value(SecretId=os.environ["MQ_SECRET"])
    return json.loads(secret["SecretString"])


def connect() -> pika.BlockingConnection:
    login = _login()
    parameters = pika.URLParameters(os.environ["MQ_URL"])  # amqps://host:5671
    parameters.credentials = pika.PlainCredentials(login["username"], login["password"])
    if os.environ["MQ_URL"].startswith("amqps"):
        parameters.ssl_options = pika.SSLOptions(ssl.create_default_context(), parameters.host)
    parameters.socket_timeout = parameters.blocked_connection_timeout = 10
    parameters.connection_attempts = 2
    return pika.BlockingConnection(parameters)


def set_up() -> None:
    """Safe to run again. RabbitMQ refuses if a queue exists with different settings."""
    with connect() as connection:
        channel = connection.channel()
        for queue in QUEUES:
            channel.queue_declare(f"{queue}.failed", durable=True, arguments={"x-queue-type": "quorum"})
            channel.queue_declare(
                f"{queue}.retry",
                durable=True,
                arguments={
                    "x-queue-type": "quorum",
                    "x-message-ttl": RETRY_AFTER_MS,
                    "x-dead-letter-exchange": "",
                    "x-dead-letter-routing-key": queue,
                },
            )
            channel.queue_declare(
                queue,
                durable=True,
                arguments={
                    "x-queue-type": "quorum",
                    # Only for a worker that dies before it can count.
                    "x-delivery-limit": 20,
                    "x-dead-letter-exchange": "",
                    "x-dead-letter-routing-key": f"{queue}.failed",
                },
            )


def send(queue: str, messages: list[dict]) -> None:
    """Returns only after RabbitMQ has confirmed every message. Otherwise it raises."""
    if not messages:
        return
    with connect() as connection:
        channel = connection.channel()
        channel.confirm_delivery()
        for message in messages:
            channel.basic_publish(
                "",
                queue,
                json.dumps(message).encode(),
                pika.BasicProperties(content_type="application/json", delivery_mode=2),
                mandatory=True,
            )


def work(queue: str, messages: list[dict], do, give_up=None) -> None:
    """Runs each message on its own, so one bad message can't hold up the rest."""
    for message in messages:
        try:
            do(message)
        except Exception as error:  # noqa: BLE001 - whatever went wrong, the message must not be lost
            tries = message.get("tries", 0) + 1
            where = f"{queue}.failed" if tries >= TRIES else f"{queue}.retry"
            print(
                json.dumps(
                    {"event": "message_failed", "to": where, "tries": tries, "error": repr(error)[:500]}
                )
            )
            # If this fails too, the error reaches Lambda and RabbitMQ keeps the original.
            send(where, [{**message, "tries": tries}])
            if tries >= TRIES and give_up:
                give_up(message)


def try_failed_again(queue: str) -> int:
    """Puts set aside messages back in line, for when the thing that broke works again."""
    moved = 0
    with connect() as connection:
        channel = connection.channel()
        for _ in range(channel.queue_declare(f"{queue}.failed", passive=True).method.message_count):
            method, _, body = channel.basic_get(f"{queue}.failed")
            if method is None:
                break
            send(queue, [{**json.loads(body), "tries": 0}])
            channel.basic_ack(method.delivery_tag)  # only after the copy is safe
            moved += 1
    return moved


def waiting() -> dict[str, int]:
    with connect() as connection:
        channel = connection.channel()
        names = [name for queue in QUEUES for name in (queue, f"{queue}.retry", f"{queue}.failed")]
        return {name: channel.queue_declare(name, passive=True).method.message_count for name in names}

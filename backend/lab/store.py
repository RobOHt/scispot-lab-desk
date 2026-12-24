"""DynamoDB. The only place that writes lab records.

One table. Everything a lab owns sits under a key that starts with its lab id:
  LAB#<lab>#SHEET#<sheet>  ROW#<id>       a row, with a version that goes up on every change
  LAB#<lab>#CHANGES        CHANGE#<id>    a proposed change
  LAB#<lab>#LOG            <time>#<id>    what happened, never edited
  LAB#<lab>#IMPORTS        IMPORT#<id>    an uploaded file
  LAB#<lab>#MACHINES       MACHINE#<id>   what people taught us about one machine's files
  SESSION#<hash>           SESSION        who is signed in, and which lab they are in
  COUNT#<what>#<day>       COUNT          daily limits

Everything expires 7 days after it was last written, because visitors get a practice lab.
"""

from __future__ import annotations

import hashlib
import os
import time
import uuid
from datetime import UTC, datetime

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

from .sheet import SHEETS, Invalid, clean_fields, clean_row_id


class NotFound(Exception):
    pass


class Conflict(Exception):
    """Someone else got there first."""


KEEP_SECONDS = 7 * 24 * 3600


def expires() -> int:
    return int(time.time()) + KEEP_SECONDS


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


class Store:
    def __init__(self, table: str | None = None):
        self.name = table or os.environ["TABLE"]
        self.table = boto3.resource("dynamodb").Table(self.name)
        self.client = self.table.meta.client

    # Reading

    def _all(self, pk: str, prefix: str, limit: int, newest_first: bool = False) -> list[dict]:
        items, start = [], {}
        # DynamoDB refuses an empty prefix.
        where = Key("pk").eq(pk) & Key("sk").begins_with(prefix) if prefix else Key("pk").eq(pk)
        while len(items) < limit:
            page = self.table.query(
                KeyConditionExpression=where,
                ScanIndexForward=not newest_first,
                Limit=limit - len(items),
                ConsistentRead=True,
                **start,
            )
            items += page["Items"]
            if "LastEvaluatedKey" not in page:
                break
            start = {"ExclusiveStartKey": page["LastEvaluatedKey"]}
        return items

    def _get(self, pk: str, sk: str) -> dict | None:
        return self.table.get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")

    def row(self, lab: str, sheet: str, row_id: str) -> dict | None:
        return self._get(f"LAB#{lab}#SHEET#{sheet}", f"ROW#{row_id}")

    def rows(self, lab: str, sheet: str, limit: int = 20_000) -> list[dict]:
        return self._all(f"LAB#{lab}#SHEET#{sheet}", "ROW#", limit)

    def change(self, lab: str, change_id: str) -> dict:
        found = self._get(f"LAB#{lab}#CHANGES", f"CHANGE#{change_id}")
        if found is None:
            raise NotFound("That change doesn't exist")
        return found

    def changes(self, lab: str, limit: int = 20_000) -> list[dict]:
        return self._all(f"LAB#{lab}#CHANGES", "CHANGE#", limit)

    def waiting(self, lab: str, sheet: str = "samples", changes: list[dict] | None = None) -> list[dict]:
        """Open suggestions, compared with each record as it is now, not as it was when the file came in."""
        rows = {row["rowId"]: row for row in self.rows(lab, sheet)}
        found = []
        for change in changes if changes is not None else self.changes(lab):
            if change["status"] != "pending" or change["sheet"] != sheet:
                continue
            row = rows.get(change["rowId"])
            before = row["fields"] if row else {}
            after = {name: value for name, value in change["after"].items() if before.get(name, "") != value}
            if after:
                found.append(
                    {k: change[k] for k in ("id", "rowId", "by", "source", "at", "line")}
                    | {"isNew": row is None, "seen": int(row["version"]) if row else 0, "after": after}
                    | {"before": {name: before.get(name, "") for name in after}}
                )
        return sorted(found, key=lambda c: (c["at"], c["line"]))

    def imports(self, lab: str) -> list[dict]:
        found = self._all(f"LAB#{lab}#IMPORTS", "IMPORT#", 200)
        return sorted(found, key=lambda item: item.get("startedAt", ""), reverse=True)

    def machines(self, lab: str) -> list[dict]:
        return self._all(f"LAB#{lab}#MACHINES", "MACHINE#", 200)

    def machine(self, lab: str, fingerprint: str) -> dict | None:
        return self._get(f"LAB#{lab}#MACHINES", f"MACHINE#{fingerprint}")

    def session(self, token_hash: str) -> dict | None:
        found = self._get(f"SESSION#{token_hash}", "SESSION")
        # DynamoDB can take days to remove an expired item, so check the time as well.
        return found if found and int(found["expires"]) > time.time() else None

    def log(self, lab: str, limit: int = 100) -> list[dict]:
        return self._all(f"LAB#{lab}#LOG", "", limit, newest_first=True)

    def import_(self, lab: str, import_id: str) -> dict | None:
        return self._get(f"LAB#{lab}#IMPORTS", f"IMPORT#{import_id}")

    # Writing

    def propose(
        self,
        lab: str,
        sheet: str,
        row_id: str,
        fields: dict,
        *,
        by: str,
        source: str,
        key: str | None = None,
        line: int = 0,
        at: str | None = None,
    ) -> dict | None:
        """Saves a suggestion. The lab record itself is not touched.

        The same key always gives the same change, so a message that arrives twice adds nothing.
        Returns None when the row already has these values.
        """
        if sheet not in SHEETS:
            raise Invalid("Unknown sheet")
        row_id = clean_row_id(row_id)
        current = self.row(lab, sheet, row_id)
        after = clean_fields(sheet, fields, partial=current is not None)
        # A blank only says that this file doesn't know. It must never erase what another file did know.
        old = current["fields"] if current else {}
        after = {name: value for name, value in after.items() if value and old.get(name, "") != value}
        if not after:
            return None
        change_id = hashlib.sha256(key.encode()).hexdigest()[:24] if key else uuid.uuid4().hex[:24]
        item = {
            "pk": f"LAB#{lab}#CHANGES",
            "sk": f"CHANGE#{change_id}",
            "id": change_id,
            "sheet": sheet,
            "rowId": row_id,
            "after": after,
            "line": line,
            "expires": expires(),
            "status": "pending",
            "by": by,
            "source": source,
            "at": at or now(),
        }
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            return self.change(lab, change_id)
        return item

    def decide(self, lab: str, change_id: str, *, approve: bool, by: str, seen: int = 0) -> dict:
        """Approve or decline. The decision, the row and the log are saved together or not at all.

        seen is the version of the record on the person's screen. If the record has changed since then,
        nothing is saved: they must look again.
        """
        change = self.change(lab, change_id)
        if change["status"] != "pending":
            raise Conflict(f"Already {change['status']} by {change['decidedBy']}")
        at, status = now(), "approved" if approve else "declined"
        current = self.row(lab, change["sheet"], change["rowId"])
        old = current["fields"] if current else {}
        writes = [
            {
                "Update": {
                    "TableName": self.name,
                    "Key": {"pk": change["pk"], "sk": change["sk"]},
                    "UpdateExpression": "SET #s = :new, decidedBy = :by, decidedAt = :at",
                    "ConditionExpression": "#s = :pending",
                    "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": {
                        ":new": status,
                        ":by": by,
                        ":at": at,
                        ":pending": "pending",
                    },
                }
            },
            {
                "Put": {
                    "TableName": self.name,
                    "Item": {
                        "pk": f"LAB#{lab}#LOG",
                        "sk": f"{at}#{change_id}",
                        "what": status,
                        "by": by,
                        "at": at,
                        **{k: change[k] for k in ("sheet", "rowId", "after", "source")},
                        "before": {name: old.get(name, "") for name in change["after"]},
                        "expires": expires(),
                        "suggestedBy": change["by"],
                    },
                    "ConditionExpression": "attribute_not_exists(pk)",
                }
            },
        ]
        if approve:
            if (int(current["version"]) if current else 0) != seen:
                raise Conflict("This record just changed. Look at it again first")
            row = {
                "pk": f"LAB#{lab}#SHEET#{change['sheet']}",
                "sk": f"ROW#{change['rowId']}",
                "lab": lab,
                "sheet": change["sheet"],
                "rowId": change["rowId"],
                "fields": {**old, **change["after"]},
                "version": seen + 1,
                "expires": expires(),
                "changedBy": by,
                "changedAt": at,
            }
            put: dict = {"TableName": self.name, "Item": row}
            if current:
                put |= {
                    "ConditionExpression": "#v = :base",
                    "ExpressionAttributeNames": {"#v": "version"},
                    "ExpressionAttributeValues": {":base": seen},
                }
            else:
                put["ConditionExpression"] = "attribute_not_exists(pk)"
            writes.append({"Put": put})
        try:
            self.client.transact_write_items(TransactItems=writes)
        except ClientError as error:
            if error.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            reasons = [reason.get("Code") for reason in error.response.get("CancellationReasons", [])]
            if not {"ConditionalCheckFailed", "TransactionConflict"} & set(reasons):
                raise
            raise Conflict("Someone else changed this at the same moment. Look at it again first") from None
        return {**change, "status": status, "decidedBy": by, "decidedAt": at}

    def save_import(self, lab: str, import_id: str, **values) -> None:
        """Adds to what is already known about this file."""
        values |= {"id": import_id, "expires": expires()}
        self.table.update_item(
            Key={"pk": f"LAB#{lab}#IMPORTS", "sk": f"IMPORT#{import_id}"},
            UpdateExpression="SET " + ", ".join(f"#{i} = :{i}" for i in range(len(values))),
            ExpressionAttributeNames={f"#{i}": name for i, name in enumerate(values)},
            ExpressionAttributeValues={f":{i}": value for i, value in enumerate(values.values())},
        )

    def settle(self, lab: str, import_id: str, at: int, chosen: int) -> None:
        """Notes which line a person chose for one problem. 0 means they left it out. Only the first answer counts."""
        try:
            self.table.update_item(
                Key={"pk": f"LAB#{lab}#IMPORTS", "sk": f"IMPORT#{import_id}"},
                UpdateExpression=f"SET problems[{at}].chosen = :chosen",
                ConditionExpression=f"attribute_exists(problems[{at}]) AND attribute_not_exists(problems[{at}].chosen)",
                ExpressionAttributeValues={":chosen": chosen},
            )
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            raise Conflict("You already chose for this one") from None

    def teach(
        self, lab: str, fingerprint: str, *, name: str, columns: dict, units: dict, words: dict, by: str
    ) -> None:
        """Remembers a person's answers for the next file from this machine."""
        for _ in range(5):
            known = self.machine(lab, fingerprint)
            old = known or {"columns": {}, "words": {}, "version": 0}
            merged = {column: dict(entries) for column, entries in old["words"].items()}
            for column, entries in words.items():
                merged.setdefault(column, {}).update(entries)
            item = {
                "pk": f"LAB#{lab}#MACHINES",
                "sk": f"MACHINE#{fingerprint}",
                "id": fingerprint,
                "name": name,
                "columns": {**old["columns"], **columns},
                "units": {**old.get("units", {}), **units},
                "words": merged,
                "version": int(old["version"]) + 1,
                "by": by,
                "at": now(),
                "expires": expires(),
            }
            try:
                self.table.put_item(
                    Item=item,
                    ConditionExpression="#v = :old" if known else "attribute_not_exists(pk)",
                    **(
                        {
                            "ExpressionAttributeNames": {"#v": "version"},
                            "ExpressionAttributeValues": {":old": int(old["version"])},
                        }
                        if known
                        else {}
                    ),
                )
                return
            except ClientError as error:
                if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
        raise Conflict("Someone else is teaching this machine right now. Try again")

    def forget(self, lab: str, fingerprint: str) -> None:
        self.table.delete_item(Key={"pk": f"LAB#{lab}#MACHINES", "sk": f"MACHINE#{fingerprint}"})

    def start(self, token_hash: str, name: str, rows: list[dict]) -> str:
        """A new visitor gets a lab of their own, with practice samples in it."""
        lab = uuid.uuid4().hex[:16]
        with self.table.batch_writer() as batch:
            for row in rows:
                fields = clean_fields("samples", row["fields"], partial=False)
                batch.put_item(
                    Item={
                        "pk": f"LAB#{lab}#SHEET#samples",
                        "sk": f"ROW#{row['rowId']}",
                        "lab": lab,
                        "sheet": "samples",
                        "rowId": row["rowId"],
                        "fields": fields,
                        "version": 1,
                        "changedBy": "Practice data",
                        "changedAt": now(),
                        "expires": expires(),
                    }
                )
        # The session comes last, so nobody can walk into a half filled lab.
        self.table.put_item(
            Item={
                "pk": f"SESSION#{token_hash}",
                "sk": "SESSION",
                "lab": lab,
                "name": name,
                "expires": expires(),
            }
        )
        return lab

    def end(self, token_hash: str) -> None:
        self.table.delete_item(Key={"pk": f"SESSION#{token_hash}", "sk": "SESSION"})

    def use(self, what: str, limit: int) -> bool:
        """Counts one use today. False once the limit is reached."""
        try:
            self.table.update_item(
                Key={"pk": f"COUNT#{what}#{now()[:10]}", "sk": "COUNT"},
                UpdateExpression="ADD used :one SET expires = :expires",
                ConditionExpression="attribute_not_exists(used) OR used < :limit",
                ExpressionAttributeValues={":one": 1, ":limit": limit, ":expires": expires()},
            )
            return True
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            return False

"""DynamoDB. The only place that writes lab records.

One table. Everything a lab owns sits under a key that starts with its lab id:
  LAB#<lab>#SHEET#<sheet>  ROW#<id>       a row, with a version that goes up on every change
  LAB#<lab>#CHANGES        CHANGE#<id>    a proposed change
  LAB#<lab>#LOG            <time>#<id>    what happened, never edited
  LAB#<lab>#IMPORTS        IMPORT#<id>    an uploaded file
"""

from __future__ import annotations

import hashlib
import os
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

    def rows(self, lab: str, sheet: str, limit: int = 500) -> list[dict]:
        return self._all(f"LAB#{lab}#SHEET#{sheet}", "ROW#", limit)

    def change(self, lab: str, change_id: str) -> dict:
        found = self._get(f"LAB#{lab}#CHANGES", f"CHANGE#{change_id}")
        if found is None:
            raise NotFound("That change doesn't exist")
        return found

    def changes(self, lab: str, limit: int = 1000) -> list[dict]:
        return self._all(f"LAB#{lab}#CHANGES", "CHANGE#", limit)

    def log(self, lab: str, limit: int = 100) -> list[dict]:
        return self._all(f"LAB#{lab}#LOG", "", limit, newest_first=True)

    def import_(self, lab: str, import_id: str) -> dict | None:
        return self._get(f"LAB#{lab}#IMPORTS", f"IMPORT#{import_id}")

    # Writing

    def propose(
        self, lab: str, sheet: str, row_id: str, fields: dict, *, by: str, source: str, key: str | None = None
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
        before = {name: current["fields"].get(name, "") for name in after} if current else {}
        if current:
            after = {name: value for name, value in after.items() if before[name] != value}
            before = {name: before[name] for name in after}
        if not after:
            return None
        change_id = hashlib.sha256(key.encode()).hexdigest()[:24] if key else uuid.uuid4().hex[:24]
        item = {
            "pk": f"LAB#{lab}#CHANGES",
            "sk": f"CHANGE#{change_id}",
            "id": change_id,
            "sheet": sheet,
            "rowId": row_id,
            "before": before,
            "after": after,
            "baseVersion": int(current["version"]) if current else 0,
            "status": "pending",
            "by": by,
            "source": source,
            "at": now(),
        }
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
        except ClientError as error:
            if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            return self.change(lab, change_id)
        return item

    def decide(self, lab: str, change_id: str, *, approve: bool, by: str) -> dict:
        """Approve or decline. The decision, the row and the log are saved together or not at all."""
        change = self.change(lab, change_id)
        if change["status"] != "pending":
            raise Conflict(f"Already {change['status']} by {change['decidedBy']}")
        at, status = now(), "approved" if approve else "declined"
        base = int(change["baseVersion"])
        writes = [
            {
                "Update": {
                    "TableName": self.name,
                    "Key": {"pk": change["pk"], "sk": change["sk"]},
                    "UpdateExpression": "SET #s = :new, decidedBy = :by, decidedAt = :at",
                    "ConditionExpression": "#s = :pending",
                    "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": {":new": status, ":by": by, ":at": at, ":pending": "pending"},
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
                        **{k: change[k] for k in ("sheet", "rowId", "before", "after", "source")},
                        "suggestedBy": change["by"],
                    },
                    "ConditionExpression": "attribute_not_exists(pk)",
                }
            },
        ]
        if approve:
            current = self.row(lab, change["sheet"], change["rowId"])
            if (int(current["version"]) if current else 0) != base:
                raise Conflict("This record changed after the suggestion was made. Look at it again first")
            row = {
                "pk": f"LAB#{lab}#SHEET#{change['sheet']}",
                "sk": f"ROW#{change['rowId']}",
                "lab": lab,
                "sheet": change["sheet"],
                "rowId": change["rowId"],
                "fields": {**(current["fields"] if current else {}), **change["after"]},
                "version": base + 1,
                "changedBy": by,
                "changedAt": at,
            }
            put: dict = {"TableName": self.name, "Item": row}
            if current:
                put |= {
                    "ConditionExpression": "#v = :base",
                    "ExpressionAttributeNames": {"#v": "version"},
                    "ExpressionAttributeValues": {":base": base},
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
        self.table.put_item(
            Item={"pk": f"LAB#{lab}#IMPORTS", "sk": f"IMPORT#{import_id}", "id": import_id, "at": now(), **values}
        )

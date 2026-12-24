"""OpenSearch, Amazon's version of Elasticsearch. A copy for searching. DynamoDB stays the truth."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from functools import cache
from urllib.parse import quote

import boto3
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

INDEX = "rows"
MAPPING = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
    "mappings": {
        "dynamic": False,
        "properties": {
            "lab": {"type": "keyword"},
            "sheet": {"type": "keyword"},
            "rowId": {"type": "keyword", "fields": {"text": {"type": "text"}}},
            "text": {"type": "text"},
        },
    },
}


class SearchError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"search answered {status}: {detail[:300]}")
        self.status = status


_session = cache(boto3.Session)  # building one takes a while, so keep it


def _call(method: str, path: str, body: dict | None = None) -> dict:
    url = f"{os.environ['SEARCH_URL'].rstrip('/')}/{path}"
    data = None if body is None else json.dumps(body).encode()
    request = AWSRequest(method=method, url=url, data=data, headers={"content-type": "application/json"})
    if url.startswith("https"):  # local tests talk plain http, without a signature
        SigV4Auth(_session().get_credentials(), "es", _session().region_name).add_auth(request)
    try:
        with urllib.request.urlopen(
            urllib.request.Request(url, data, dict(request.headers), method=method), timeout=10
        ) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as error:
        raise SearchError(error.code, error.read().decode(errors="replace")) from None


def set_up() -> None:
    try:
        _call("PUT", INDEX, MAPPING)
    except SearchError as error:
        if "resource_already_exists" not in str(error):
            raise


def save(row: dict) -> None:
    """Messages can arrive late or twice. The version stops an old copy from replacing a newer one."""
    document = {
        "lab": row["lab"],
        "sheet": row["sheet"],
        "rowId": row["rowId"],
        "fields": row["fields"],
        "version": int(row["version"]),
        "text": " ".join(value for value in row["fields"].values() if value),
    }
    key = quote(f"{row['lab']}|{row['sheet']}|{row['rowId']}", safe="")
    try:
        _call("PUT", f"{INDEX}/_doc/{key}?version={int(row['version'])}&version_type=external", document)
    except SearchError as error:
        if error.status != 409:
            raise


def remove(row: dict) -> None:
    key = quote(f"{row['lab']}|{row['sheet']}|{row['rowId']}", safe="")
    try:
        _call("DELETE", f"{INDEX}/_doc/{key}")
    except SearchError as error:
        if error.status != 404:
            raise


def find(lab: str, words: str, limit: int = 50) -> list[dict]:
    query = {
        "size": limit,
        "query": {
            "bool": {
                "filter": [{"term": {"lab": lab}}],
                "minimum_should_match": 1,
                "should": [
                    {"term": {"rowId": {"value": words, "case_insensitive": True, "boost": 5}}},
                    {"prefix": {"rowId": {"value": words, "case_insensitive": True, "boost": 2}}},
                    {"match": {"text": {"query": words, "operator": "and", "fuzziness": "AUTO"}}},
                ],
            }
        },
    }
    return [hit["_source"] for hit in _call("POST", f"{INDEX}/_search", query)["hits"]["hits"]]

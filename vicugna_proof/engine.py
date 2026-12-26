"""Read-only checks on inline documents and explicitly granted files."""

import json
import time

from . import FIELD_VERSIONS, __version__
from .contracts import (
    MAX_BYTES_SCANNED,
    MAX_CHECKS,
    ContractError,
    occurrences,
    validate_request,
    validate_result,
    validate_schema,
)
from .fields import compare
from .sources import load_document

IDENTITY = ("contractVersion", "requestId", "inputSetSha256", "rulesSha256")
MAX_HITS = 10_000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def _result(request, status, checked=0, findings=None, unverified=None, error=None):
    response = {key: request[key] for key in IDENTITY}
    response.update(
        engineVersion=__version__,
        status=status,
        checkedCount=checked,
        findings=findings or [],
        unverified=unverified or [],
    )
    if request["contractVersion"] in FIELD_VERSIONS:
        response["matches"] = []
    if error is not None:
        response["error"] = error
    return response


def inspect_literals(request):
    """Check each document/rule pair once, retaining overlapping byte ranges."""
    inputs, rules = request["inputs"], request["rules"]
    if len(inputs) * len(rules) > MAX_CHECKS:
        return _result(request, "failed", error="check-limit")
    if sum(len(doc.get("text", "").encode()) for doc in inputs) * len(rules) > MAX_BYTES_SCANNED:
        return _result(request, "failed", error="scan-limit")

    # Bound repeated IDs before validating or serializing the response as a whole.
    available = MAX_RESPONSE_BYTES
    checked, findings, skipped = 0, [], []
    for doc in inputs:
        doc_id = doc["documentId"]
        if "inputRef" in doc:
            skipped.append({"documentId": doc_id, "reason": "reader-unavailable"})
            continue
        data = doc["text"].encode()
        for rule in rules:
            checked += 1
            needle = rule["literal"].encode()
            message = (
                "未記入の印が残っています。"
                if rule["kind"] == "missing-marker"
                else "指定された禁止語があります。"
            )
            for start in occurrences(data, needle):
                if len(findings) >= MAX_HITS:
                    return _result(request, "failed", error="finding-limit")
                hit = {
                    "documentId": doc_id,
                    "code": rule["code"],
                    "message": message,
                    "location": {
                        "kind": "utf8-range",
                        "startByte": start,
                        "endByte": start + len(needle),
                    },
                }
                available -= len(json.dumps(hit, ensure_ascii=False).encode()) + 1
                if available < 0:
                    return _result(request, "failed", error="response-limit")
                findings.append(hit)
    status = "unverified" if skipped else "findings" if findings else "clean"
    return _result(request, status, checked, findings, skipped)


def inspect_fields(request, grants):
    documents = {}
    layouts = {r["documentId"]: r.get("layout") for r in request["rules"]}
    deadline = time.monotonic() + 15
    for doc in request["inputs"]:
        if time.monotonic() >= deadline:
            return _result(request, "failed", error="reader-timeout")
        doc_id = doc["documentId"]
        documents[doc_id] = load_document(doc, grants, layouts.get(doc_id))
    result = _result(request, "clean")
    available = MAX_RESPONSE_BYTES - 4096
    for rule in request["rules"]:
        group, item = compare(rule, documents)
        available -= len(json.dumps(item, ensure_ascii=False).encode()) + 1
        if available < 0:
            return _result(request, "failed", error="response-limit")
        result[group].append(item)
    result["checkedCount"] = len(result["matches"]) + len(result["findings"])
    if result["unverified"]:
        result["status"] = "unverified"
    elif result["findings"]:
        result["status"] = "findings"
    return result


def check(request, *, engine=None, grants=None):
    """Return a validated (response, exit code). Malformed envelopes raise ContractError."""
    try:
        validate_request(request)
    except ContractError as exc:
        # A structurally invalid envelope cannot safely identify the response.
        validate_schema("CheckRequest", request)
        response = _result(request, "failed", error=str(exc))
    else:
        try:
            if engine is not None:
                response = engine(request)
            elif request["contractVersion"] in FIELD_VERSIONS:
                response = inspect_fields(request, grants or {})
            else:
                response = inspect_literals(request)
            code = validate_result(request, response)
            return response, code
        except ContractError:
            response = _result(request, "failed", error="invalid-engine-response")
        except OSError:
            response = _result(request, "failed", error="engine-unavailable")
    return response, validate_result(request, response)

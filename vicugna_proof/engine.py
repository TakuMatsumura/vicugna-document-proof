"""Read-only checks on inline UTF-8 documents. No inputRef is dereferenced."""

import json

from . import __version__
from .contracts import ContractError, validate_request, validate_result, validate_schema

IDENTITY = ("contractVersion", "requestId", "inputSetSha256", "rulesSha256")
MAX_CHECKS = 10_000
MAX_BYTES_SCANNED = 64 * 1024 * 1024
MAX_HITS = 10_000
MAX_RESPONSE_BYTES = 4 * 1024 * 1024


def _result(request, status, checked=0, findings=None, unverified=None, error=None):
    response = {key: request[key] for key in IDENTITY}
    response.update(engineVersion=__version__, status=status, checkedCount=checked,
                    findings=findings or [], unverified=unverified or [])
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
            message = ("未記入の印が残っています。" if rule["kind"] == "missing-marker"
                       else "指定された禁止語があります。")
            start = data.find(needle)
            while start >= 0:
                if len(findings) >= MAX_HITS:
                    return _result(request, "failed", error="finding-limit")
                hit = {
                    "documentId": doc_id, "code": rule["code"], "message": message,
                    "location": {"kind": "utf8-range", "startByte": start,
                                 "endByte": start + len(needle)},
                }
                available -= len(json.dumps(hit, ensure_ascii=False).encode()) + 1
                if available < 0:
                    return _result(request, "failed", error="response-limit")
                findings.append(hit)
                start = data.find(needle, start + 1)
    status = "unverified" if skipped else "findings" if findings else "clean"
    return _result(request, status, checked, findings, skipped)


def check(request, *, engine=inspect_literals):
    """Return a validated (response, exit code). Malformed envelopes raise ContractError."""
    try:
        validate_request(request)
    except ContractError as exc:
        # A structurally invalid envelope cannot safely identify the response.
        validate_schema("CheckRequest", request)
        response = _result(request, "failed", error=str(exc))
    else:
        try:
            response = engine(request)
            code = validate_result(request, response)
            return response, code
        except ContractError:
            response = _result(request, "failed", error="invalid-engine-response")
        except OSError:
            response = _result(request, "failed", error="engine-unavailable")
    return response, validate_result(request, response)

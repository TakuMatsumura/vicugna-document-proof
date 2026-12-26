"""Exact label and row selection. Evidence always refers to the original text."""

import re
from dataclasses import dataclass, field
from datetime import date

_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_DATE = re.compile(r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})")
_JAPANESE_DATE = re.compile(r"([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日")
_YEN = re.compile(r"([0-9]+|[1-9][0-9]{0,2}(?:,[0-9]{3})+) *(万?)円")
_LABEL_VALUE = re.compile(r"^([^:：]+)[:：](.*)$")


def normalize(kind, value):
    """Return None for unsupported or ambiguous values. Never guess a zero."""
    if kind == "exact-text":
        # No whitespace, digit, or Unicode normalization for transcription checks.
        if value.strip() and not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]", value):
            return value
        return None
    value = value.translate(_DIGITS)
    if kind == "identifier":
        return value if re.fullmatch(r"[a-zA-Z0-9]+(?:-[a-zA-Z0-9]+)*", value) else None
    if kind == "integer-yen":
        match = _YEN.fullmatch(value)
        if match and len(value) <= 64:
            return int(match[1].replace(",", "")) * (10000 if match[2] else 1)
    if kind == "date":
        match = _DATE.fullmatch(value)
        if match:
            ymd = match[1], match[3], match[4]
        elif match := _JAPANESE_DATE.fullmatch(value):
            ymd = match.groups()
        else:
            return None
        try:
            return date(*map(int, ymd))
        except ValueError:
            pass
    return None


def _value(text, location, line=None, start=0):
    value = text.strip(" \t　")
    if location is None:
        left = len(text) - len(text.lstrip(" \t　"))
        offset = start + len(text[:left].encode())
        location = {
            "kind": "utf8-range",
            "line": line,
            "startByte": offset,
            "endByte": offset + len(value.encode()),
        }
    return {"value": value, "location": location}


def _cells(line, number, start):
    cells = []
    for match in re.finditer(r"\|([^|]*)(?=\|)", line):
        # Offsets are accumulated once per cell, including delimiters.
        cells.append(_value(match[1], None, number, start + 1))
        start += 1 + len(match[1].encode())
    return cells


@dataclass
class Document:
    labels: dict = field(default_factory=dict)
    tables: list = field(default_factory=list)
    records: list = field(default_factory=list)
    error: str | None = None

    def add_line(self, text, location=None, line=None, start=0):
        match = _LABEL_VALUE.fullmatch(text)
        if match:
            label = match[1].strip(" \t　")
            if location and location["kind"] == "page":
                # PDF extraction can insert spaces at Japanese/Latin boundaries.
                label = re.sub(r"(?<=[^\x00-\x7f]) +(?=[A-Za-z])", "", label)
            offset = start + len(text[: match.start(2)].encode())
            self.labels.setdefault(label, []).append(_value(match[2], location, line, offset))

    @classmethod
    def markdown(cls, raw):
        if (
            len(raw) > 2 << 20
            or raw.count(b"|") > 50000
            or raw.count(b"\n") + raw.count(b"\r") > 100000
        ):
            return cls(error="text-limit")
        doc = cls()
        rows = []

        def finish_table():
            if (
                len(rows) >= 2
                and len(rows[0]) == len(rows[1])
                and all(re.fullmatch(r":?-{3,}:?", c["value"]) for c in rows[1])
            ):
                doc.tables.append([rows[0], *rows[2:]])
            rows.clear()

        offset = 0
        for number, data in enumerate(raw.splitlines(keepends=True), 1):
            line = data.rstrip(b"\r\n").decode()
            start = offset
            offset += len(data)
            if number == 1 and line.startswith("\ufeff"):
                start += 3
                line = line[1:]
            if line.startswith("|") and (rows or line.endswith("|")):
                # An unsupported row could hide another candidate for the same key.
                if "\\|" in line or not line.endswith("|"):
                    return cls(error="irregular-table")
                rows.append(_cells(line, number, start))
            else:
                finish_table()
                doc.add_line(line, line=number, start=start)
        finish_table()
        return doc

    @classmethod
    def extracted(cls, parts):
        doc = cls()
        if "pairs" in parts:
            for label, text, location in parts["pairs"]:
                doc.labels.setdefault(label, []).append({"value": text, "location": location})
            return doc
        for record in parts.get("records", ()):
            doc.records.append({
                label: _value(text, location) for label, (text, location) in record.items()
            })
        for text, location in parts["lines"]:
            doc.add_line(text, location)
        for number, rows in enumerate(parts["tables"], 1):
            doc.tables.append(
                [
                    [
                        _value(text, {"kind": "cell", "table": number, "row": r, "column": c})
                        for c, text in enumerate(row, 1)
                    ]
                    for r, row in enumerate(rows, 1)
                ]
            )
        return doc

    def select(self, rule):
        if self.error:
            return [], self.error
        label, key = rule["label"], rule.get("rowKey")
        hits = [] if key else list(self.labels.get(label, ()))
        for record in self.records:
            if key:
                row_id = record.get(key["label"])
                if label in record and not row_id:
                    return [], "ambiguous-column"
                if not row_id or row_id["value"] != key["value"]:
                    continue
                if label not in record:
                    # A second incomplete row can conceal a duplicate ID.
                    return [], "field-missing"
            if label in record:
                hits.append(record[label])
        for table in self.tables:
            if not table:
                continue
            headers = [cell["value"] for cell in table[0]]
            if any(len(row) != len(headers) for row in table):
                return [], "irregular-table"
            if len(table) == 1 and len(headers) == 2 and headers[0] == label and not key:
                # A one-row Word name/value pair has no separate header row.
                if table[0][0]["location"]["kind"] == "cell":
                    hits.append(table[0][1])
            elif label in headers:
                if headers.count(label) != 1 or (key and headers.count(key["label"]) != 1):
                    return [], "ambiguous-column"
                column = headers.index(label)
                key_column = headers.index(key["label"]) if key else None
                for row in table[1:]:
                    if key is None or row[key_column]["value"] == key["value"]:
                        hits.append(row[column])
            elif not key and len(headers) == 2:
                hits.extend(row[1] for row in table[1:] if row[0]["value"] == label)
        if not hits:
            return [], "field-missing"
        if len(hits) > 1:
            return hits, "multiple-candidates"
        if normalize(rule["type"], hits[0]["value"]) is None:
            return hits, "invalid-value"
        return hits, None


def evidence(document, rule):
    candidates, error = document.select(rule)
    limit = 4096 if rule["type"] == "exact-text" else 512
    if len(candidates) > 32 or any(len(c["value"]) > limit for c in candidates):
        return [], "candidate-limit"
    return candidates, error


def compare(rule, documents):
    """Each field is either measured once or explicitly unverified."""
    item = {"code": rule["code"], "documentId": rule["documentId"]}
    hits, error = evidence(documents[rule["documentId"]], rule)
    if error:
        return "unverified", dict(item, reason=error, side="target", candidates=hits)
    if "referenceId" in rule:
        refs, error = evidence(documents[rule["referenceId"]], rule)
        if error:
            return "unverified", dict(item, reason=error, side="reference", candidates=refs)
        item["reference"] = refs[0]
        expected = refs[0]["value"]
    else:
        expected = rule["expected"]
    item["actual"] = hits[0]
    equal = normalize(rule["type"], hits[0]["value"]) == normalize(rule["type"], expected)
    return ("matches" if equal else "findings"), item

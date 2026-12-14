"""資料一式の項目照合の例。信頼できるサンプル用です。README.md を参照してください。"""
import argparse
import hashlib
import io
import json
from datetime import date
from pathlib import Path
import re
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def norm(raw):
    return unicodedata.normalize("NFKC", raw).strip()


def label(raw):
    # PDF抽出時に「案件 ID」のように空白が入ることがある。
    return re.sub(r"\s+", "", norm(raw))


def convert(kind, raw):
    value = norm(raw)
    if kind == "id":
        if not re.fullmatch(r"[A-Za-z0-9-]+", value):
            raise ValueError("ID形式")
        return value
    if kind == "yen":
        hit = re.fullmatch(r"([0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\s*(万?)円", value)
        if not hit:
            raise ValueError("金額形式")
        return int(hit[1].replace(",", "")) * (10000 if hit[2] else 1)
    if kind == "date":
        hit = re.fullmatch(r"([0-9]{4})\s*年\s*([0-9]{1,2})\s*月\s*([0-9]{1,2})\s*日", value)
        if hit:
            y, m, d = hit.groups()
        else:
            hit = re.fullmatch(r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})", value)
            if not hit:
                raise ValueError("日付形式")
            y, _, m, d = hit.groups()
        return date(int(y), int(m), int(d)).isoformat()
    raise ValueError("未対応の型")


def lines(ext, data):
    if ext == ".md":
        for n, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
            yield f"{n}行", line
    elif ext == ".docx":
        with ZipFile(io.BytesIO(data)) as doc:
            tree = ET.fromstring(doc.read("word/document.xml"))
        body = tree.find(W + "body")
        # 本文直下の通常段落専用。表や変更履歴を解釈しない。
        if body is None or any(next(body.iter(W + tag), None) is not None
                               for tag in ("tbl", "del", "ins", "drawing", "fldSimple", "fldChar", "vanish", "br", "tab")):
            raise ValueError("未対応の文書構造")
        for n, p in enumerate(body.findall(W + "p"), 1):
            yield f"本文{n}段落", "".join(t.text or "" for t in p.iter(W + "t"))
    elif ext == ".pdf":
        pdf = PdfReader(io.BytesIO(data))
        for p, page in enumerate(pdf.pages, 1):
            text = page.extract_text() or ""
            if not text.strip():
                raise ValueError("抽出できないページ")
            for n, line in enumerate(text.splitlines(), 1):
                yield f"{p}ページ・抽出{n}行", line
    else:
        raise ValueError("未対応の拡張子")


def audit(reference, documents, rules=ROOT / "rules.json"):
    spec = rules.read_bytes()
    raw = reference.read_bytes()
    config = json.loads(spec)
    expected = json.loads(raw)
    targets = {k: convert(t, expected[k]) for k, t in config["fields"].items()}
    if not targets or set(documents) != set(config["labels"]):
        raise ValueError("検査項目と資料の組み合わせを確認してください。")
    report = {"reference": reference.name, "reference_sha256": digest(raw),
              "rules_sha256": digest(spec), "files": {}, "checks": []}
    for role, pairs in config["labels"].items():
        if set(pairs) != set(targets) or len(set(map(label, pairs.values()))) != len(targets):
            raise ValueError("項目名の不足または重複")
        path = documents[role]
        item = {"name": path.name}
        report["files"][role] = item
        problem = ""
        try:
            data = path.read_bytes()
            item["sha256"] = digest(data)
            source = list(lines(path.suffix.lower(), data))
        except FileNotFoundError:
            problem = "ファイルなし"
        except Exception as exc:
            problem = "抽出不能または未対応"
            item["exception"] = type(exc).__name__
        if problem:
            source = []
        for key, caption in pairs.items():
            row = {"document": role, "field": key, "label": caption, "expected": expected[key]}
            found = []
            for where, line in source:
                part = re.split("[:：]", line, maxsplit=1)
                if len(part) == 2 and label(part[0]) == label(caption):
                    found.append({"where": where, "raw": part[1].strip()})
            row["matches"] = found
            if problem or len(found) != 1:
                row.update(status="未検証", reason=problem or ("候補が複数" if found else "指定欄なし"))
            else:
                try:
                    value = convert(config["fields"][key], found[0]["raw"])
                    row.update(normalized=value, status="一致" if value == targets[key] else "差異")
                except ValueError:
                    row.update(status="未検証", reason="形式不明")
            report["checks"].append(row)
        for marker in config["markers"]:
            for where, line in source:
                if marker in line:
                    report["checks"].append({"document": role, "field": "未記入印",
                                              "matches": [{"where": where, "raw": marker}], "status": "要修正"})
    report["result"] = "要確認" if any(r["status"] != "一致" for r in report["checks"]) else "指定項目一致"
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="信頼できる日本語サンプル向け項目照合デモ")
    for field in ("reference", "proposal", "estimate", "order"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--rules", type=Path, default=ROOT / "rules.json")
    args = parser.parse_args()
    outcome = audit(args.reference, {"提案書": args.proposal, "見積書": args.estimate,
                                      "発注書": args.order}, args.rules)
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
    raise SystemExit(0 if outcome["result"] == "指定項目一致" else 1)

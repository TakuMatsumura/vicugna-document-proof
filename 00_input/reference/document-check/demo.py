"""Run 10 regression scenarios. Writes JSON results to stdout."""
import json
import sys
from check import ROOT, audit
F = ROOT / "fixtures"
standard = {"提案書": "proposal.md", "見積書": "estimate.docx", "発注書": "order.pdf"}
fields = ("案件ID", "税込総額", "納入期限")
tests = [
    ("単位・全角・日付の表記差", {}, []),
    ("参考額は正しいが見積欄に誤り", {"見積書": "edited.docx"}, [("見積書", "税込総額", "差異")]),
    ("旧納期の発注書", {"発注書": "old-order.pdf"}, [("発注書", "納入期限", "差異")]),
    ("税込欄を税抜欄に変更", {"見積書": "pretax.docx"}, [("見積書", "税込総額", "未検証")]),
    ("同じ税込欄が2つ", {"見積書": "duplicate.docx"}, [("見積書", "税込総額", "未検証")]),
    ("発注書が画像のみ", {"発注書": "scan.pdf"}, [("発注書", k, "未検証") for k in fields]),
    ("発注書が欠落", {"発注書": "missing.pdf"}, [("発注書", k, "未検証") for k in fields]),
    ("IDのゼロ欠落", {"提案書": "bad-id.md"}, [("提案書", "案件ID", "差異")]),
    ("3書類の金額がすべて旧版", {"基準": "revised.json"}, [(doc, "税込総額", "差異") for doc in standard]),
    ("未記入印が残存", {"提案書": "draft.md"}, [("提案書", "未記入印", "要修正")]),
]


def verify():
    outcomes = []
    for number, (title, changes, exceptions) in enumerate(tests, 1):
        inputs = {role: F / changes.get(role, filename) for role, filename in standard.items()}
        report = audit(F / changes.get("基準", "approved.json"), inputs)
        expected = {(role, key): "一致" for role in standard for key in fields}
        expected.update({(role, key): status for role, key, status in exceptions})
        actual = [(r["document"], r["field"], r["status"]) for r in report["checks"]]
        if sorted(actual) != sorted((r, k, s) for (r, k), s in expected.items()):
            raise AssertionError((number, expected, actual))
        if report["result"] != ("要確認" if exceptions else "指定項目一致"):
            raise AssertionError(number)
        if number == 2:
            row = next(r for r in report["checks"] if r["status"] == "差異")
            if row["normalized"] != 3000000 or row["matches"][0]["where"] != "本文5段落":
                raise AssertionError(row)
        print(f"{number:02} OK   {title}  {report['result']}", file=sys.stderr)
        outcomes.append({"scenario": number, "name": title, "report": report})
    print(f"{len(outcomes)} 件のシナリオで期待結果と一致", file=sys.stderr)
    return outcomes


if __name__ == "__main__":
    print(json.dumps(verify(), ensure_ascii=False, indent=2))

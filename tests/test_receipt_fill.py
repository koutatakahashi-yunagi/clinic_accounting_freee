import datetime as dt
import json
import os

from clinic_accounting import receipt_fill, receipts
from conftest import TODAY


def blank(id_):
    return {"id": id_, "status": "confirmed", "mime_type": "application/pdf", "receipt_metadatum": {"partner_name": "", "issue_date": None, "amount": None}}


def test_export_writes_private_files(api, cfg, tmp_path):
    api.receipts = [blank(1), blank(2)]
    items = receipts.build_items(api, cfg, today=TODAY)
    out = receipt_fill.export_incomplete(api, items, tmp_path / "x")
    manifest = json.loads((out / "manifest.json").read_text())
    assert [m["receipt_id"] for m in manifest] == [1, 2]
    assert oct(os.stat(out).st_mode)[-3:] == "700"
    assert oct(os.stat(manifest[0]["file"]).st_mode)[-3:] == "600"
    assert manifest[0]["file"].endswith("1.pdf")


def entry(**kw):
    base = dict(receipt_id=1, partner_name="株式会社大創産業", issue_date="2026-11-25", amount=440)
    return receipt_fill.FillEntry(**{**base, **kw})


def test_validation():
    today = dt.date(2026, 12, 1)
    assert entry().validate(today) == []
    assert entry(partner_name="夕凪在宅診療所").validate(today)
    assert entry(issue_date="2026/11/25").validate(today)
    assert entry(issue_date="2020-01-01").validate(today)
    assert entry(amount="440").validate(today)
    assert entry(amount=0).validate(today)
    assert entry(document_type="bill").validate(today)
    assert entry(invoice_registration_number="T123").validate(today)
    assert entry(invoice_registration_number="T7240001022681").validate(today) == []


def test_body_and_apply_skips_invalid(api, tmp_path):
    good = entry(invoice_registration_number="T7240001022681", document_type="receipt")
    bad = entry(receipt_id=2, amount=-1)
    done = receipt_fill.apply_entries(api, [good, bad])
    assert [e.receipt_id for e in done] == [1]
    path, body = api.posts[-1]
    assert path == "/api/1/receipts/1"
    assert body == {
        "receipt_metadatum": {"partner_name": "株式会社大創産業", "issue_date": "2026-11-25", "amount": 440},
        "document_type": "receipt",
        "invoice_registration_number": "T7240001022681",
        "qualified_invoice": "qualified",
    }


def test_load_and_cleanup(api, cfg, tmp_path):
    api.receipts = [blank(1), blank(2)]
    out = receipt_fill.export_incomplete(api, receipts.build_items(api, cfg, today=TODAY), tmp_path)
    j = tmp_path / "fill.json"
    j.write_text(json.dumps({"entries": [{"receipt_id": 1, "partner_name": "A商店", "issue_date": "2026-11-20", "amount": 100, "note": "メモ"}]}))
    entries = receipt_fill.load_entries(j)
    assert entries[0].note == "メモ"
    assert receipt_fill.cleanup_exported(entries, out) == 1
    assert not (out / "1.pdf").exists() and (out / "2.pdf").exists()
    assert [m["receipt_id"] for m in json.loads((out / "manifest.json").read_text())] == [2]


def test_filled_receipt_is_classified(api, cfg):
    r = blank(1)
    r["receipt_metadatum"] = entry().to_body()["receipt_metadatum"]
    api.receipts = [r]
    (item,) = receipts.build_items(api, cfg, today=TODAY)
    assert item.status == receipts.AUTO and item.rule.account == "消耗品費"

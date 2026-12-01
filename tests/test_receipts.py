from clinic_accounting import receipts
from conftest import ROOT, TODAY


def r(id_, partner, amount, date="2026-11-20"):
    return {"id": id_, "status": "confirmed", "receipt_metadatum": {"partner_name": partner, "amount": amount, "issue_date": date}}


def test_rules_file_loads():
    rules = receipts.load_rules(ROOT / "receipt_rules.toml")
    assert len(rules) > 10


def test_classification_and_bodies(api, cfg):
    api.receipts = [
        r(1, "株式会社大創産業", 1320),
        r(2, "ｴﾈｵｽｾﾙﾌ南野SS", 5280),  # 半角カナでも一致
        r(3, "国民健康保険団体連合会", 1098691),
        r(4, "株式会社鐙", 3290),
        r(5, "謎の商店", 999),
        r(6, "", None, None),
        r(7, "IVRy", 17094),
    ]
    api.deals = [{"id": 50, "type": "expense", "issue_date": "2026-11-21", "amount": 17094, "deal_origin_name": "自動で経理"}]
    items = {i.receipt["id"]: i for i in receipts.build_items(api, cfg, today=TODAY)}
    assert items[1].status == receipts.AUTO
    assert items[1].body["details"][0]["account_item_id"] == 102  # 消耗品費
    assert items[1].body["receipt_ids"] == [1]
    assert "payments" not in items[1].body
    assert items[2].status == receipts.AUTO and items[2].rule.account == "車両費"
    assert items[3].status == receipts.SKIP
    assert items[4].status == receipts.REVIEW and items[4].body["details"][0]["tax_code"] == 163
    assert items[5].status == receipts.UNKNOWN
    assert items[6].status == receipts.INCOMPLETE
    assert items[7].status == receipts.DUPLICATE

    created = receipts.apply_items(api, cfg, list(items.values()))
    assert sorted(i.receipt["id"] for i, _ in created) == [1, 2]
    text = receipts.format_items(list(items.values()))
    assert "[自動登録] 2件" in text and "[重複] 1件" in text


def test_payment_from_rule(api, cfg, tmp_path):
    rules = tmp_path / "rules.toml"
    rules.write_text('[[rule]]\nkeywords=["ツルハ"]\naccount="消耗品費"\npayment="現金"\n')
    cfg.receipts.rules_path = str(rules)
    api.receipts = [r(1, "ツルハドラッグ", 830)]
    (item,) = receipts.build_items(api, cfg, today=TODAY)
    assert item.body["payments"] == [{"amount": 830, "from_walletable_type": "wallet", "from_walletable_id": 2, "date": "2026-11-20"}]

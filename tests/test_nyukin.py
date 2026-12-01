import datetime as dt

from clinic_accounting import nyukin, zengin
from conftest import TODAY, build_zengin

DETAILS = [(10000, "0")] * 43 + [(3000, "1")]  # 振替済 43件 430,000円
GROSS = 430000


def plan_for(api, cfg, details=DETAILS, mmdd="1127"):
    return nyukin.build_plan(api, cfg, zengin.parse(build_zengin(mmdd, details)), today=TODAY)


def test_infer_date_rolls_back_year():
    assert nyukin.infer_date("1127", dt.date(2026, 12, 1)) == dt.date(2026, 11, 27)
    assert nyukin.infer_date("1227", dt.date(2027, 1, 10)) == dt.date(2026, 12, 27)


def test_fee_from_deposit_txn(api, cfg):
    api.wallet_txns = [
        {"id": 1, "date": "2026-12-09", "amount": GROSS - 9460, "description": "ﾊﾏｷﾞﾝﾌｱｲﾅﾝｽ(ｶ", "status": 1},
        {"id": 2, "date": "2026-12-09", "amount": 5000, "description": "ﾊﾏｷﾞﾝﾌｱｲﾅﾝｽ(ｶ", "status": 1},
    ]
    plan = plan_for(api, cfg)
    assert plan.can_apply, plan.issues
    assert plan.fee == 9460 and plan.net == GROSS - 9460
    assert plan.due_date == dt.date(2026, 12, 9)
    rev, fee = plan.body["details"]
    assert (rev["account_item_id"], rev["tax_code"], rev["amount"]) == (100, 23, GROSS)
    assert (fee["account_item_id"], fee["tax_code"], fee["amount"]) == (101, 136, -9460)
    assert plan.body["partner_id"] == 77 and plan.body["issue_date"] == "2026-11-27"
    # 患者情報は freee に送らない
    assert "000001" not in str(plan.body)


def test_estimated_fee_without_deposit(api, cfg):
    plan = plan_for(api, cfg)
    assert plan.can_apply
    assert plan.fee == 43 * 220
    assert plan.due_date == dt.date(2026, 11, 27) + dt.timedelta(days=13)
    assert "見込み" in plan.fee_source


def test_blocks_when_fee_unknown(api, cfg):
    cfg.nyukin.fee_per_item = 0
    plan = plan_for(api, cfg)
    assert not plan.can_apply
    assert any("手数料を確定できません" in i for i in plan.issues)


def test_skips_existing_deal(api, cfg):
    api.deals = [{"id": 1, "type": "income", "issue_date": "2026-11-27", "partner_id": 77, "ref_number": None, "details": [{"amount": GROSS}]}]
    plan = plan_for(api, cfg)
    assert plan.existing_deal and not plan.can_apply


def test_blocks_request_data(api, cfg):
    plan = plan_for(api, cfg, details=[(1000, " ")])
    assert not plan.can_apply


def test_apply_adds_memo_tag(api, cfg):
    plan = plan_for(api, cfg)
    deal = nyukin.apply_plan(api, cfg, plan)
    path, body = api.posts[-1]
    assert path == "/api/1/deals" and deal["id"]
    assert all(d["tag_ids"] == [555] for d in body["details"])
    assert "payments" not in body  # 未決済で登録し、自動で経理で消込
    assert "未収として残ります" in nyukin.format_plan(plan)

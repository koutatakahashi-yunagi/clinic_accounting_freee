"""口座振替（患者自己負担分）の入金消込。

これまでの手作業の記帳（2026-10 浜銀ファイナンス分）に合わせた形で freee に取引を作る:

  収入取引 / 取引先: 浜銀ファイナンス / 発生日: 引落日 / 支払期日: 入金日
    明細1  売上高   非課売上     +振替済総額    「患者負担分 …」
    明細2  外注費   課対仕入10%  −口座振替手数料（控除行）
  → 取引金額 = 入金額。未決済で登録し、入金明細は freee「自動で経理」で消し込む。

患者単位の情報（患者ID・氏名・金額内訳）は freee に送らず、手元のレポートにだけ出す。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .masters import Api, Masters, normalize
from .zengin import ZenginDetail, ZenginFile


def infer_date(mmdd: str, today: dt.date) -> dt.date:
    """MMDD に年を補う。未来すぎる（今日+31日超）なら前年とみなす。"""
    month, day = int(mmdd[:2]), int(mmdd[2:])
    d = dt.date(today.year, month, day)
    if d > today + dt.timedelta(days=31):
        d = dt.date(today.year - 1, month, day)
    return d


@dataclass
class NyukinPlan:
    transfer_date: dt.date
    ref_number: str
    gross: int
    success_count: int
    failed: list[ZenginDetail]
    fee: int | None = None
    fee_source: str = "未確定"
    due_date: dt.date | None = None
    deposit_txn: dict[str, Any] | None = None
    existing_deal: dict[str, Any] | None = None
    issues: list[str] = field(default_factory=list)  # 登録を止める問題
    notes: list[str] = field(default_factory=list)
    body: dict[str, Any] | None = None

    @property
    def net(self) -> int | None:
        return None if self.fee is None else self.gross - self.fee

    @property
    def can_apply(self) -> bool:
        return not self.issues and self.existing_deal is None and self.body is not None


def _find_deposit(api: Api, masters: Masters, cfg: Config, plan: NyukinPlan) -> None:
    c = cfg.nyukin
    if not c.deposit_walletable:
        plan.notes.append("deposit_walletable 未設定のため入金明細は探していません")
        return
    w = masters.walletable(c.deposit_walletable)
    txns = api.get_all(
        "/api/1/wallet_txns",
        "wallet_txns",
        walletable_type=w.type,
        walletable_id=w.id,
        entry_side="income",
        start_date=plan.transfer_date.isoformat(),
        end_date=(plan.transfer_date + dt.timedelta(days=c.deposit_search_days)).isoformat(),
    )
    kw = normalize(c.deposit_description_keyword)
    expected_fee = c.fee_per_item * plan.success_count if c.fee_per_item else None
    cands = [
        t
        for t in txns
        if kw in normalize(t["description"])
        and 0 <= plan.gross - t["amount"] <= plan.gross * c.max_fee_ratio
    ]
    if not cands:
        return
    # 見込み手数料に近いもの → 消込待ちのもの → 日付の早いもの の順に優先
    def score(t: dict[str, Any]) -> tuple[int, int, str]:
        fee = plan.gross - t["amount"]
        return (abs(fee - expected_fee) if expected_fee is not None else 0, 0 if t["status"] == 1 else 1, t["date"])

    best = min(cands, key=score)
    plan.deposit_txn = best
    plan.fee = plan.gross - best["amount"]
    plan.fee_source = f"入金明細から逆算（{best['date']} {best['amount']:,}円）"
    plan.due_date = dt.date.fromisoformat(best["date"])
    if expected_fee is not None and plan.fee != expected_fee:
        plan.notes.append(f"手数料が見込み（{plan.success_count}件×{c.fee_per_item}円={expected_fee:,}円）と異なります: {plan.fee:,}円")
    if best["status"] != 1:
        plan.notes.append(f"入金明細のステータスが消込待ちではありません（status={best['status']}）")


def _find_existing(api: Api, plan: NyukinPlan, partner_id: int) -> None:
    deals = api.get_all(
        "/api/1/deals",
        "deals",
        type="income",
        partner_id=partner_id,
        start_issue_date=(plan.transfer_date - dt.timedelta(days=5)).isoformat(),
        end_issue_date=(plan.transfer_date + dt.timedelta(days=5)).isoformat(),
    )
    for d in deals:
        if d.get("ref_number") == plan.ref_number or any(x["amount"] == plan.gross for x in d.get("details", [])):
            plan.existing_deal = d
            return


def build_plan(api: Api, cfg: Config, zf: ZenginFile, today: dt.date | None = None) -> NyukinPlan:
    today = today or dt.date.today()
    if not zf.headers:
        raise ValueError("ヘッダレコード（区分1）がありません")
    header = zf.headers[0]
    transfer_date = infer_date(header.transfer_date_mmdd, today)
    plan = NyukinPlan(
        transfer_date=transfer_date,
        ref_number=f"ZENGIN-{header.consignor_code}-{transfer_date:%Y%m%d}",
        gross=zf.success_amount,
        success_count=len(zf.succeeded),
        failed=zf.failed,
    )

    if len(zf.headers) > 1:
        plan.issues.append(f"ヘッダが{len(zf.headers)}件あります（複数の引落日を1ファイルに含むデータは未対応）")
    if not zf.is_result_data:
        plan.issues.append("振替結果が入っていません（依頼データの可能性）。振替結果データを渡してください")
    if mism := zf.trailer_mismatches():
        plan.issues.append("トレーラと明細が一致しません: " + " / ".join(mism))
    if plan.gross <= 0:
        plan.issues.append("振替済の明細がありません")
        return plan

    c = cfg.nyukin
    masters = Masters(api)
    partner_id = masters.partner_id(c.partner)
    _find_existing(api, plan, partner_id)
    if plan.existing_deal:
        plan.notes.append(f"登録済みの取引があります: https://secure.freee.co.jp/deals#deal_id={plan.existing_deal['id']}")
        return plan

    _find_deposit(api, masters, cfg, plan)
    if plan.fee is None:
        plan.due_date = transfer_date + dt.timedelta(days=c.deposit_lag_days)
        if c.fee_per_item:
            plan.fee = c.fee_per_item * plan.success_count
            plan.fee_source = f"見込み（{plan.success_count}件×{c.fee_per_item}円、入金明細はまだ無し）"
            plan.notes.append("入金後に手数料が見込みと一致するか確認してください")
        else:
            plan.issues.append("入金明細が見つからず手数料を確定できません（入金後に再実行するか fee_per_item を設定）")
            return plan

    details: list[dict[str, Any]] = [
        {
            "account_item_id": masters.account_item_id(c.revenue_account),
            "tax_code": masters.tax_code(c.revenue_tax),
            "amount": plan.gross,
            "description": f"患者負担分 口座振替 {transfer_date.month}/{transfer_date.day}引落 {plan.success_count}件",
        }
    ]
    if plan.fee:
        details.append(
            {
                "account_item_id": masters.account_item_id(c.fee_account),
                "tax_code": masters.tax_code(c.fee_tax),
                "amount": -plan.fee,
                "description": f"口座振替手数料 {plan.success_count}件",
            }
        )
    plan.body = {
        "issue_date": transfer_date.isoformat(),
        "due_date": plan.due_date.isoformat() if plan.due_date else None,
        "type": "income",
        "partner_id": partner_id,
        "ref_number": plan.ref_number,
        "details": details,
    }
    return plan


def apply_plan(api: Api, cfg: Config, plan: NyukinPlan) -> dict[str, Any]:
    if not plan.can_apply:
        raise RuntimeError("この計画は登録できません: " + " / ".join(plan.issues or ["登録済み"]))
    assert plan.body is not None
    tag_id = Masters(api).tag_id(cfg.freee.memo_tag, create=True)
    body = {k: v for k, v in plan.body.items() if v is not None}
    body["details"] = [{**d, "tag_ids": [tag_id]} for d in body["details"]]
    return api.post("/api/1/deals", body)["deal"]


def format_plan(plan: NyukinPlan) -> str:
    y = lambda n: f"{n:,}円" if n is not None else "未確定"  # noqa: E731
    lines = [
        f"■ 口座振替 入金消込（{plan.transfer_date:%Y-%m-%d} 引落）",
        f"  振替済   : {plan.success_count}件 {y(plan.gross)}",
        f"  手数料   : {y(plan.fee)}  [{plan.fee_source}]",
        f"  入金額   : {y(plan.net)}  入金日(支払期日): {plan.due_date or '-'}",
        f"  管理番号 : {plan.ref_number}",
    ]
    if plan.failed:
        lines.append(f"  振替不能 : {len(plan.failed)}件 {sum(d.amount for d in plan.failed):,}円（未収として残ります）")
        for d in plan.failed:
            lines.append(f"    - 患者ID {d.patient_id} {d.depositor_name} {d.amount:,}円 {d.result_name}")
    for n in plan.notes:
        lines.append(f"  ※ {n}")
    for i in plan.issues:
        lines.append(f"  ✖ {i}")
    if plan.existing_deal:
        lines.append("  → 登録済みのためスキップ")
    elif plan.can_apply:
        lines.append("  → --apply で freee に未決済の収入取引として登録できます")
    return "\n".join(lines)

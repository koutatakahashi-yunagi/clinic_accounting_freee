"""ファイルボックスの証憑（レシート・請求書）から支出取引を作る。

1. 取引未登録（category=without_deal）の証憑を取得
2. freee の OCR 結果（取引先名・日付・金額）を receipt_rules.toml のルールで勘定科目・税区分に分類
3. 同額・近い日付の支出取引が既にあれば重複としてスキップ（カード明細の「自動で経理」等）
4. --apply 時、status=auto のものだけ証憑を添付した支出取引として登録

決済口座がルールで決まらないものは未決済で登録する（カード・銀行は「自動で経理」で消込、
現金・立替・事業主借は freee 上で決済を登録する）。
"""

from __future__ import annotations

import datetime as dt
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .masters import Api, Masters, normalize

AUTO, REVIEW, SKIP, UNKNOWN, INCOMPLETE, DUPLICATE = "auto", "review", "skip", "unknown", "incomplete", "duplicate"
STATUS_LABEL = {
    AUTO: "自動登録",
    REVIEW: "要確認",
    SKIP: "対象外",
    UNKNOWN: "ルールなし",
    INCOMPLETE: "OCR未完了",
    DUPLICATE: "重複",
}


@dataclass
class Rule:
    keywords: list[str]
    account: str = ""
    tax: str = "課対仕入10%"
    payment: str = "unsettled"  # unsettled / 口座名 / 事業主借
    description: str = ""
    review: bool = False
    skip: str = ""  # 空でなければ対象外（理由）
    note: str = ""

    def matches(self, partner_name: str) -> bool:
        p = normalize(partner_name)
        return bool(p) and any(normalize(k) in p for k in self.keywords)


def load_rules(path: str | Path) -> list[Rule]:
    data = tomllib.loads(Path(path).expanduser().read_text())
    rules = [Rule(**r) for r in data.get("rule", [])]
    for r in rules:
        if not r.skip and not r.account:
            raise ValueError(f"ルール {r.keywords} に account がありません")
    return rules


@dataclass
class ReceiptItem:
    receipt: dict[str, Any]
    status: str
    reason: str = ""
    rule: Rule | None = None
    duplicate_of: dict[str, Any] | None = None
    body: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def meta(self) -> dict[str, Any]:
        return self.receipt.get("receipt_metadatum") or {}

    @property
    def partner_name(self) -> str:
        return self.meta.get("partner_name") or ""

    @property
    def amount(self) -> int | None:
        return self.meta.get("amount")

    @property
    def issue_date(self) -> str | None:
        return self.meta.get("issue_date")


def classify(receipt: dict[str, Any], rules: list[Rule]) -> ReceiptItem:
    item = ReceiptItem(receipt=receipt, status=UNKNOWN)
    if not item.amount or not item.issue_date:
        item.status, item.reason = (
            INCOMPLETE,
            "freee 上で取引先・日付・金額が空です（メール取込の証憑は freee が自動で読み取らないため、"
            "ファイルボックスで入力するか、今後の OCR 取込機能で補完）",
        )
        return item
    rule = next((r for r in rules if r.matches(item.partner_name)), None)
    if rule is None:
        item.reason = f"取引先「{item.partner_name or '（空）'}」に一致するルールがありません"
        return item
    item.rule = rule
    if rule.skip:
        item.status, item.reason = SKIP, rule.skip
    elif rule.review:
        item.status, item.reason = REVIEW, rule.note or "ルールで要確認に指定"
    else:
        item.status = AUTO
    return item


def _mark_duplicates(api: Api, items: list[ReceiptItem], window: int) -> None:
    targets = [i for i in items if i.status in (AUTO, REVIEW, UNKNOWN)]
    if not targets:
        return
    dates = [dt.date.fromisoformat(i.issue_date) for i in targets]  # type: ignore[arg-type]
    deals = api.get_all(
        "/api/1/deals",
        "deals",
        type="expense",
        start_issue_date=(min(dates) - dt.timedelta(days=window)).isoformat(),
        end_issue_date=(max(dates) + dt.timedelta(days=window)).isoformat(),
    )
    for item, d in zip(targets, dates):
        for deal in deals:
            if deal["amount"] == item.amount and abs((dt.date.fromisoformat(deal["issue_date"]) - d).days) <= window:
                item.status, item.duplicate_of = DUPLICATE, deal
                item.reason = (
                    f"同額の支出取引が既にあります（{deal['issue_date']} {deal.get('deal_origin_name', '')}）。"
                    "必要ならその取引に証憑を添付してください"
                )
                break


def _build_body(masters: Masters, item: ReceiptItem) -> dict[str, Any]:
    rule = item.rule
    assert rule is not None and item.amount is not None
    body: dict[str, Any] = {
        "issue_date": item.issue_date,
        "type": "expense",
        "details": [
            {
                "account_item_id": masters.account_item_id(rule.account),
                "tax_code": masters.tax_code(rule.tax),
                "amount": item.amount,
                "description": rule.description or item.partner_name,
            }
        ],
        "receipt_ids": [item.receipt["id"]],
    }
    if rule.payment and rule.payment != "unsettled":
        w = masters.walletable(rule.payment)
        body["payments"] = [
            {
                "amount": item.amount,
                "from_walletable_type": w.type,
                "from_walletable_id": w.id,
                "date": item.issue_date,
            }
        ]
    return body


def build_items(api: Api, cfg: Config, today: dt.date | None = None) -> list[ReceiptItem]:
    today = today or dt.date.today()
    rules = load_rules(cfg.rules_path)
    receipts = api.get_all(
        "/api/1/receipts",
        "receipts",
        limit=3000,
        category="without_deal",
        start_date=(today - dt.timedelta(days=cfg.receipts.lookback_days)).isoformat(),
        end_date=today.isoformat(),
    )
    items = [classify(r, rules) for r in receipts if r.get("status") == "confirmed"]
    _mark_duplicates(api, items, cfg.receipts.duplicate_window_days)

    masters = Masters(api)
    for item in items:
        if item.status in (AUTO, REVIEW):
            try:
                item.body = _build_body(masters, item)
            except KeyError as e:
                item.status, item.reason = REVIEW, f"マスタ解決エラー: {e}"
    return items


def apply_items(api: Api, cfg: Config, items: list[ReceiptItem]) -> list[tuple[ReceiptItem, dict[str, Any]]]:
    todo = [i for i in items if i.status == AUTO and i.body]
    if not todo:
        return []
    tag_id = Masters(api).tag_id(cfg.freee.memo_tag, create=True)
    created = []
    for item in todo:
        assert item.body is not None
        body = {**item.body, "details": [{**d, "tag_ids": [tag_id]} for d in item.body["details"]]}
        created.append((item, api.post("/api/1/deals", body)["deal"]))
    return created


def format_items(items: list[ReceiptItem]) -> str:
    if not items:
        return "■ 取引未登録の証憑はありません"
    order = [AUTO, REVIEW, UNKNOWN, INCOMPLETE, DUPLICATE, SKIP]
    lines = [f"■ 証憑 → 支出取引（未登録 {len(items)}件）"]
    for st in order:
        group = [i for i in items if i.status == st]
        if not group:
            continue
        lines.append(f"\n[{STATUS_LABEL[st]}] {len(group)}件")
        for i in sorted(group, key=lambda x: x.issue_date or ""):
            amt = f"{i.amount:,}円" if i.amount else "-"
            head = f"  {i.issue_date or '----------'} {amt:>10} {i.partner_name[:24] or '（取引先なし）'}"
            if i.rule and not i.rule.skip:
                pay = "未決済" if i.rule.payment == "unsettled" else i.rule.payment
                head += f" → {i.rule.account} / {i.rule.tax} / {pay}"
            lines.append(head)
            if i.reason:
                lines.append(f"      {i.reason}")
            lines.append(f"      https://secure.freee.co.jp/receipts/{i.receipt['id']}")
    return "\n".join(lines)

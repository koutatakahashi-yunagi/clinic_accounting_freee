"""証憑の「発行元・発行日・金額」を人（または Claude）が読み取って freee に書き戻す。

freee はメール取込の証憑を自動で読み取らないため、取引先・日付・金額が空のまま残る。
  1. export: 空欄の証憑ファイルを手元の非公開フォルダに取り出し、一覧（manifest.json）を作る
  2. 人または Claude がファイルを読み、fill 用の JSON を書く
  3. fill: JSON を検証して freee の証憑メタデータ（PUT /api/1/receipts/{id}）を更新する
更新後は通常の `receipts` コマンドで分類・取引登録の対象になる。
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .masters import Api
from .receipts import INCOMPLETE, ReceiptItem

DEFAULT_EXPORT_DIR = Path("~/.cache/clinic_accounting_freee/receipts")
MANIFEST = "manifest.json"
EXT = {
    "application/pdf": ".pdf",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/heic": ".heic",
    "image/gif": ".gif",
    "image/webp": ".webp",
}
DOC_TYPES = {"receipt", "invoice", "other"}
T_NUMBER = re.compile(r"^T[1-9]\d{12}$")


# ---- export ------------------------------------------------------------------
def export_incomplete(api: Api, items: list[ReceiptItem], out_dir: str | Path = DEFAULT_EXPORT_DIR) -> Path:
    """OCR未完了の証憑をダウンロードし、manifest.json と fill 用テンプレートを書く。"""
    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)  # 患者情報を含む書類（国保連の通知など）もあるため本人のみ

    manifest = []
    for item in items:
        if item.status != INCOMPLETE:
            continue
        r = item.receipt
        path = out / f"{r['id']}{EXT.get(r.get('mime_type', ''), '.bin')}"
        path.write_bytes(api.get_bytes(f"/api/1/receipts/{r['id']}/download"))
        os.chmod(path, 0o600)
        manifest.append(
            {
                "receipt_id": r["id"],
                "file": str(path),
                "mime_type": r.get("mime_type"),
                "uploaded_at": r.get("created_at"),
                "freee_url": f"https://secure.freee.co.jp/receipts/{r['id']}",
            }
        )
    _write_private(out / MANIFEST, manifest)
    return out


def _write_private(path: Path, data: Any) -> None:
    path.touch(mode=0o600)
    os.chmod(path, 0o600)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2))


# ---- fill --------------------------------------------------------------------
@dataclass
class FillEntry:
    receipt_id: int
    partner_name: str
    issue_date: str
    amount: int
    document_type: str | None = None
    invoice_registration_number: str | None = None
    note: str = ""  # 人向けメモ（freee には送らない）
    errors: list[str] = field(default_factory=list)

    def validate(self, today: dt.date | None = None) -> list[str]:
        today = today or dt.date.today()
        errs: list[str] = []
        if not self.partner_name or not self.partner_name.strip():
            errs.append("発行元が空です")
        elif any(k in self.partner_name for k in ("夕凪在宅診療所", "高橋幸大", "高橋 幸大")):
            errs.append("発行元が当院（宛名）になっています")
        try:
            d = dt.date.fromisoformat(self.issue_date)
            if not (today - dt.timedelta(days=400) <= d <= today + dt.timedelta(days=60)):
                errs.append(f"発行日が範囲外です: {self.issue_date}")
        except (TypeError, ValueError):
            errs.append(f"発行日が YYYY-MM-DD ではありません: {self.issue_date!r}")
        if not isinstance(self.amount, int) or isinstance(self.amount, bool) or self.amount <= 0:
            errs.append(f"金額は正の整数（円）で指定してください: {self.amount!r}")
        if self.document_type is not None and self.document_type not in DOC_TYPES:
            errs.append(f"document_type は {sorted(DOC_TYPES)} のいずれか: {self.document_type!r}")
        if self.invoice_registration_number and not T_NUMBER.match(self.invoice_registration_number):
            errs.append(f"登録番号は T+13桁: {self.invoice_registration_number!r}")
        self.errors = errs
        return errs

    def to_body(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "receipt_metadatum": {
                "partner_name": self.partner_name.strip(),
                "issue_date": self.issue_date,
                "amount": self.amount,
            }
        }
        if self.document_type:
            body["document_type"] = self.document_type
        if self.invoice_registration_number:
            body["invoice_registration_number"] = self.invoice_registration_number
            body["qualified_invoice"] = "qualified"
        return body


def load_entries(path: str | Path) -> list[FillEntry]:
    data = json.loads(Path(path).expanduser().read_text())
    if isinstance(data, dict):
        data = data.get("entries", [])
    return [FillEntry(**{k: v for k, v in e.items() if k in FillEntry.__dataclass_fields__ and k != "errors"}) for e in data]


def apply_entries(api: Api, entries: list[FillEntry]) -> list[FillEntry]:
    """検証を通ったものだけ freee の証憑メタデータを更新し、更新したものを返す。"""
    done = []
    for e in entries:
        if e.validate():
            continue
        api.put(f"/api/1/receipts/{e.receipt_id}", e.to_body())
        done.append(e)
    return done


def cleanup_exported(entries: list[FillEntry], out_dir: str | Path = DEFAULT_EXPORT_DIR) -> int:
    """書き戻し済みの証憑ファイルを手元から消す（manifest も更新）。"""
    out = Path(out_dir).expanduser()
    mpath = out / MANIFEST
    if not mpath.exists():
        return 0
    ids = {e.receipt_id for e in entries}
    manifest = json.loads(mpath.read_text())
    removed = 0
    for m in manifest:
        if m["receipt_id"] in ids and Path(m["file"]).exists():
            Path(m["file"]).unlink()
            removed += 1
    _write_private(mpath, [m for m in manifest if m["receipt_id"] not in ids])
    return removed


def format_entries(entries: list[FillEntry]) -> str:
    lines = [f"■ 証憑メタデータの書き戻し（{len(entries)}件）"]
    for e in entries:
        mark = "✖" if e.errors else "✔"
        t = f" {e.invoice_registration_number}" if e.invoice_registration_number else ""
        lines.append(f"  {mark} {e.receipt_id} {e.issue_date} {e.amount:>10,}円 {e.partner_name}{t}" if isinstance(e.amount, int) else f"  {mark} {e.receipt_id} {e}")
        if e.note:
            lines.append(f"      メモ: {e.note}")
        for err in e.errors:
            lines.append(f"      ✖ {err}")
    return "\n".join(lines)

"""テスト用の架空データと freee API のフェイク。実在の患者・口座情報は使わない。"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any

import pytest

from clinic_accounting.config import Config, FreeeConfig, NyukinConfig, ReceiptsConfig

ROOT = Path(__file__).resolve().parents[1]


def _pad(s: str, n: int) -> bytes:
    b = s.encode("cp932")
    assert len(b) <= n, (s, n)
    return b.ljust(n, b" ")


def zengin_header(mmdd: str, consignor: str = "1234567890") -> bytes:
    rec = b"1" + b"91" + b"0" + consignor.encode() + _pad("ﾃｽﾄｸﾘﾆﾂｸ", 40) + mmdd.encode()
    rec += b"0138" + _pad("ﾖｺﾊﾏ", 15) + b"001" + _pad("ﾃｽﾄ", 15) + b"1" + b"0000001"
    return rec.ljust(120, b" ")


def zengin_detail(amount: int, patient_id: str, result: str, name: str = "ﾃｽﾄ ﾀﾛｳ") -> bytes:
    rec = b"2" + b"0009" + _pad("ﾐﾂｲｽﾐﾄﾓ", 15) + b"123" + _pad("ﾎﾝﾃﾝ", 15) + b"    " + b"1" + b"7654321"
    rec += _pad(name, 30) + f"{amount:010d}".encode() + b"0" + ("12345678" + "000000" + patient_id).encode()
    rec += result.encode()
    assert len(rec) == 112
    return rec.ljust(120, b" ")


def zengin_trailer(details: list[tuple[int, str]]) -> bytes:
    ok = [a for a, r in details if r == "0"]
    ng = [a for a, r in details if r not in ("0", " ")]
    rec = b"8" + f"{len(details):06d}{sum(a for a, _ in details):012d}".encode()
    rec += f"{len(ok):06d}{sum(ok):012d}{len(ng):06d}{sum(ng):012d}".encode()
    return rec.ljust(120, b" ")


def build_zengin(mmdd: str, details: list[tuple[int, str]], newline: bool = True) -> bytes:
    recs = [zengin_header(mmdd)]
    recs += [zengin_detail(a, f"{i + 1:06d}", r) for i, (a, r) in enumerate(details)]
    recs += [zengin_trailer(details), b"9".ljust(120, b" ")]
    return (b"\r\n" if newline else b"").join(recs)


class FakeApi:
    company_id = 999

    def __init__(self) -> None:
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.deals: list[dict[str, Any]] = []
        self.wallet_txns: list[dict[str, Any]] = []
        self.receipts: list[dict[str, Any]] = []
        self.tags: list[dict[str, Any]] = []

    def get(self, path: str, **q: Any) -> Any:
        if path == "/api/1/account_items":
            names = ["売上高", "外注費", "消耗品費", "通信費", "車両費", "会議費", "事業主借"]
            return {"account_items": [{"id": 100 + i, "name": n} for i, n in enumerate(names)]}
        if path.startswith("/api/1/taxes/companies/"):
            names = {23: "非課売上", 136: "課対仕入10%", 163: "課対仕入8%（軽）", 37: "非課仕入"}
            return {"taxes": [{"code": c, "name_ja": n, "available": True} for c, n in names.items()]}
        if path == "/api/1/walletables":
            return {"walletables": [{"id": 1, "type": "bank_account", "name": "テスト銀行"}, {"id": 2, "type": "wallet", "name": "現金"}]}
        if path == "/api/1/partners":
            return {"partners": [{"id": 77, "name": "浜銀ファイナンス"}]}
        return self._list(path, **q)

    def _list(self, path: str, offset: int = 0, limit: int = 100, **q: Any) -> Any:
        if path == "/api/1/deals":
            rows = [
                d
                for d in self.deals
                if d["type"] == q.get("type", d["type"])
                and q["start_issue_date"] <= d["issue_date"] <= q["end_issue_date"]
                and ("partner_id" not in q or d.get("partner_id") == q["partner_id"])
            ]
            return {"deals": rows[offset : offset + limit]}
        if path == "/api/1/wallet_txns":
            rows = [t for t in self.wallet_txns if q["start_date"] <= t["date"] <= q["end_date"]]
            return {"wallet_txns": rows[offset : offset + limit]}
        if path == "/api/1/receipts":
            return {"receipts": self.receipts[offset : offset + limit]}
        if path == "/api/1/tags":
            return {"tags": self.tags[offset : offset + limit]}
        raise AssertionError(f"unexpected GET {path}")

    def get_all(self, path: str, key: str, limit: int = 100, **q: Any) -> list[dict[str, Any]]:
        return self._list(path, limit=10**6, **q)[key]

    def get_bytes(self, path: str, **q: Any) -> bytes:
        return b"%PDF-1.4 fake " + path.encode()

    def put(self, path: str, body: dict[str, Any]) -> Any:
        self.posts.append((path, body))
        return {"receipt": {"id": int(path.rsplit("/", 1)[1]), **body}}

    def post(self, path: str, body: dict[str, Any]) -> Any:
        self.posts.append((path, body))
        if path == "/api/1/tags":
            tag = {"id": 555, "name": body["name"]}
            self.tags.append(tag)
            return {"tag": tag}
        if path == "/api/1/deals":
            return {"deal": {"id": 9000 + len(self.posts), **body}}
        raise AssertionError(f"unexpected POST {path}")


@pytest.fixture
def api() -> FakeApi:
    return FakeApi()


@pytest.fixture
def cfg() -> Config:
    return Config(
        freee=FreeeConfig(company_id=999),
        nyukin=NyukinConfig(deposit_walletable="テスト銀行", fee_per_item=220),
        receipts=ReceiptsConfig(rules_path=str(ROOT / "receipt_rules.toml")),
    )


TODAY = dt.date(2026, 12, 1)

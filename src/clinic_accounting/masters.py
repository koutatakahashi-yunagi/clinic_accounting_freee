"""事業所マスタ（勘定科目・税区分・口座・取引先・メモタグ）の名前 → ID 解決。

設定ファイルやルールは名前で書き、実行時に API から ID を引く。
ID のハードコードを避けることで、科目の追加・並べ替えがあっても壊れない。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any, Protocol


class Api(Protocol):
    company_id: int

    def get(self, path: str, **query: Any) -> Any: ...
    def post(self, path: str, body: dict[str, Any]) -> Any: ...
    def put(self, path: str, body: dict[str, Any]) -> Any: ...
    def get_bytes(self, path: str, **query: Any) -> bytes: ...
    def get_all(self, path: str, key: str, limit: int = 100, **query: Any) -> list[dict[str, Any]]: ...


def normalize(s: str | None) -> str:
    """全角/半角・大文字小文字の揺れを吸収した比較用文字列。"""
    return unicodedata.normalize("NFKC", s or "").lower().replace(" ", "").replace("　", "")


@dataclass
class Walletable:
    type: str  # bank_account / credit_card / wallet / private_account_item
    id: int
    name: str


class Masters:
    def __init__(self, api: Api):
        self.api = api
        self._accounts: dict[str, int] | None = None
        self._taxes: dict[str, int] | None = None
        self._walletables: list[Walletable] | None = None
        self._partners: dict[str, int] = {}
        self._tags: dict[str, int] | None = None

    # ---- 勘定科目 -----------------------------------------------------------
    def _account_map(self) -> dict[str, int]:
        if self._accounts is None:
            items = self.api.get("/api/1/account_items")["account_items"]
            self._accounts = {a["name"]: a["id"] for a in items if a.get("available", True)}
        return self._accounts

    def account_item_id(self, name: str) -> int:
        try:
            return self._account_map()[name]
        except KeyError:
            raise KeyError(f"勘定科目「{name}」が freee に見つかりません") from None

    # ---- 税区分 -------------------------------------------------------------
    def tax_code(self, name_ja: str) -> int:
        if self._taxes is None:
            taxes = self.api.get(f"/api/1/taxes/companies/{self.api.company_id}")["taxes"]
            self._taxes = {t["name_ja"]: t["code"] for t in taxes if t.get("available", True)}
        try:
            return self._taxes[name_ja]
        except KeyError:
            raise KeyError(f"税区分「{name_ja}」が freee で利用できません") from None

    # ---- 口座 ---------------------------------------------------------------
    def walletable(self, name: str) -> Walletable:
        """口座名で検索。"事業主借" など勘定科目名ならプライベート資金として返す。"""
        if self._walletables is None:
            ws = self.api.get("/api/1/walletables")["walletables"]
            self._walletables = [Walletable(w["type"], w["id"], w["name"]) for w in ws]
        for w in self._walletables:
            if w.name == name:
                return w
        if name in ("事業主借", "役員借入金"):
            return Walletable("private_account_item", self.account_item_id(name), name)
        raise KeyError(f"口座「{name}」が freee に見つかりません")

    # ---- 取引先 -------------------------------------------------------------
    def partner_id(self, name: str) -> int:
        if name not in self._partners:
            found = self.api.get("/api/1/partners", keyword=name, limit=100)["partners"]
            exact = [p for p in found if normalize(p["name"]) == normalize(name)]
            if not exact:
                raise KeyError(f"取引先「{name}」が freee に見つかりません")
            self._partners[name] = exact[0]["id"]
        return self._partners[name]

    # ---- メモタグ -----------------------------------------------------------
    def tag_id(self, name: str, create: bool = False) -> int | None:
        """自動登録した取引の目印となるメモタグ。create=True なら無ければ作る。"""
        if self._tags is None:
            self._tags = {t["name"]: t["id"] for t in self.api.get_all("/api/1/tags", "tags", limit=3000)}
        if name not in self._tags and create:
            tag = self.api.post("/api/1/tags", {"name": name})["tag"]
            self._tags[name] = tag["id"]
        return self._tags.get(name)

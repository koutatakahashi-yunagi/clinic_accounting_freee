"""全銀協フォーマット（預金口座振替結果データ・120バイト固定長）のパーサ。

YunagiHomeCare/hermes/scripts/zengin_nyukin_to_sheet.py のパース部分を移植したもの。
データレコード内の連続32桁数字ブロック（0-indexed [80:112]）の分解:
  - [80:90]   引落金額（10桁）
  - [90:91]   新規コード（0=継続 / 1=初回 / 2=変更）
  - [91:111]  顧客番号（20桁、末尾6桁 = 当院の患者ID）
  - [111:112] 振替結果コード（0=振替済 / 1=資金不足 / 2=取引なし ...）
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

RECORD_BYTE_LEN = 120

TRANSFER_RESULTS: dict[str, str] = {
    "0": "振替済",
    "1": "資金不足",
    "2": "取引なし",
    "3": "預金者都合による振替停止",
    "4": "口座振替依頼書なし",
    "8": "委託者都合による振替停止",
    "9": "その他",
    "": "未処理（依頼データ）",
}


@dataclass
class ZenginHeader:
    kind_code: str
    consignor_code: str
    consignor_name: str
    transfer_date_mmdd: str
    bank_code: str
    bank_name: str


@dataclass
class ZenginDetail:
    no: int
    transfer_date_mmdd: str
    patient_id: str
    depositor_name: str
    amount: int
    result_code: str  # "" は依頼データ（結果未設定）

    @property
    def result_name(self) -> str:
        return TRANSFER_RESULTS.get(self.result_code, f"不明({self.result_code})")

    @property
    def succeeded(self) -> bool:
        return self.result_code == "0"

    @property
    def failed(self) -> bool:
        return self.result_code not in ("0", "")


@dataclass
class ZenginTrailer:
    total_count: int
    total_amount: int
    success_count: int
    success_amount: int
    failed_count: int
    failed_amount: int


@dataclass
class ZenginFile:
    headers: list[ZenginHeader] = field(default_factory=list)
    details: list[ZenginDetail] = field(default_factory=list)
    trailers: list[ZenginTrailer] = field(default_factory=list)
    has_end: bool = False

    @property
    def succeeded(self) -> list[ZenginDetail]:
        return [d for d in self.details if d.succeeded]

    @property
    def failed(self) -> list[ZenginDetail]:
        return [d for d in self.details if d.failed]

    @property
    def success_amount(self) -> int:
        return sum(d.amount for d in self.succeeded)

    @property
    def is_result_data(self) -> bool:
        """振替結果が入っている（依頼データではない）か。"""
        return any(d.result_code != "" for d in self.details)

    def trailer_mismatches(self) -> list[str]:
        """トレーラ（区分8）と明細集計の不一致項目を返す。空なら一致。"""
        if not self.trailers:
            return ["トレーラレコードがありません"]
        t = {
            "合計件数": sum(x.total_count for x in self.trailers),
            "合計金額": sum(x.total_amount for x in self.trailers),
            "振替済件数": sum(x.success_count for x in self.trailers),
            "振替済金額": sum(x.success_amount for x in self.trailers),
            "振替不能件数": sum(x.failed_count for x in self.trailers),
            "振替不能金額": sum(x.failed_amount for x in self.trailers),
        }
        c = {
            "合計件数": len(self.details),
            "合計金額": sum(d.amount for d in self.details),
            "振替済件数": len(self.succeeded),
            "振替済金額": self.success_amount,
            "振替不能件数": len(self.failed),
            "振替不能金額": sum(d.amount for d in self.failed),
        }
        return [f"{k}: トレーラ={t[k]:,} / 明細集計={c[k]:,}" for k in t if t[k] != c[k]]


def _field(rec: bytes, start: int, end: int, strip: bool = True) -> str:
    text = rec[start:end].decode("cp932", errors="replace")
    return text.strip() if strip else text


def _int_field(rec: bytes, start: int, end: int, name: str, line_no: int) -> int:
    s = _field(rec, start, end)
    if not s:
        return 0
    if not s.isdigit():
        raise ValueError(f"{line_no}行目 {name} が数値ではありません: {s!r}")
    return int(s)


def split_records(raw: bytes) -> list[bytes]:
    """CP932 / UTF-8、改行あり/なしの生データを120バイトCP932レコードに分割する。"""
    if not raw or not raw.strip():
        raise ValueError("入力データが空です")

    try:
        text = raw.decode("utf-8-sig")
        is_utf8_text = any(ord(ch) > 127 for ch in text)
    except UnicodeDecodeError:
        is_utf8_text = False

    data = text.encode("cp932", errors="replace") if is_utf8_text else raw
    has_newlines = b"\n" in data or b"\r" in data

    records: list[bytes] = []
    if has_newlines:
        for idx, line in enumerate(data.splitlines(), 1):
            if not line:
                continue
            if len(line) > RECORD_BYTE_LEN:
                raise ValueError(f"{idx}行目が120バイトを超えています（{len(line)}バイト）")
            records.append(line.ljust(RECORD_BYTE_LEN, b" "))
    else:
        if len(data) % RECORD_BYTE_LEN != 0:
            raise ValueError(f"改行なしデータのバイト長が120の倍数ではありません: {len(data)}バイト")
        records = [data[i : i + RECORD_BYTE_LEN] for i in range(0, len(data), RECORD_BYTE_LEN)]

    if not records:
        raise ValueError("有効な全銀協レコードが見つかりませんでした")
    return records


def parse(raw: bytes) -> ZenginFile:
    result = ZenginFile()
    current: ZenginHeader | None = None

    for line_no, rec in enumerate(split_records(raw), 1):
        rec_type = _field(rec, 0, 1, strip=False)
        if rec_type == "1":
            current = ZenginHeader(
                kind_code=_field(rec, 1, 3),
                consignor_code=_field(rec, 4, 14),
                consignor_name=_field(rec, 14, 54),
                transfer_date_mmdd=_field(rec, 54, 58),
                bank_code=_field(rec, 58, 62),
                bank_name=_field(rec, 62, 77),
            )
            result.headers.append(current)
        elif rec_type == "2":
            customer_no = _field(rec, 91, 111)
            result.details.append(
                ZenginDetail(
                    no=len(result.details) + 1,
                    transfer_date_mmdd=current.transfer_date_mmdd if current else "",
                    patient_id=customer_no[-6:].zfill(6) if customer_no else "",
                    depositor_name=_field(rec, 50, 80),
                    amount=_int_field(rec, 80, 90, "引落金額", line_no),
                    result_code=_field(rec, 111, 112),
                )
            )
        elif rec_type == "8":
            result.trailers.append(
                ZenginTrailer(
                    total_count=_int_field(rec, 1, 7, "合計件数", line_no),
                    total_amount=_int_field(rec, 7, 19, "合計金額", line_no),
                    success_count=_int_field(rec, 19, 25, "振替済件数", line_no),
                    success_amount=_int_field(rec, 25, 37, "振替済金額", line_no),
                    failed_count=_int_field(rec, 37, 43, "振替不能件数", line_no),
                    failed_amount=_int_field(rec, 43, 55, "振替不能金額", line_no),
                )
            )
        elif rec_type == "9":
            result.has_end = True
        else:
            raise ValueError(f"{line_no}行目に未知のレコード区分があります: {rec_type!r}")

    return result


def parse_file(path: str | Path) -> ZenginFile:
    return parse(Path(path).expanduser().read_bytes())

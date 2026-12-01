from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_PATH = Path("~/.config/clinic_accounting_freee/config.toml")


@dataclass
class FreeeConfig:
    company_id: int
    token_path: str = "~/.config/clinic_accounting_freee/token.json"
    memo_tag: str = "clinic_accounting_freee"


@dataclass
class NyukinConfig:
    partner: str = "浜銀ファイナンス"
    revenue_account: str = "売上高"
    revenue_tax: str = "非課売上"
    fee_account: str = "外注費"
    fee_tax: str = "課対仕入10%"
    fee_per_item: int = 0  # 税込/件。0 なら入金明細からの逆算のみ
    deposit_walletable: str = ""
    deposit_description_keyword: str = "ﾊﾏｷﾞﾝﾌｱｲﾅﾝｽ"
    deposit_lag_days: int = 13
    deposit_search_days: int = 25
    max_fee_ratio: float = 0.1  # 逆算した手数料が総額のこの割合を超えたら別入金とみなす


@dataclass
class ReceiptsConfig:
    lookback_days: int = 60
    duplicate_window_days: int = 3
    rules_path: str = "receipt_rules.toml"


@dataclass
class Config:
    freee: FreeeConfig
    nyukin: NyukinConfig = field(default_factory=NyukinConfig)
    receipts: ReceiptsConfig = field(default_factory=ReceiptsConfig)
    base_dir: Path = Path(".")

    @property
    def rules_path(self) -> Path:
        p = Path(self.receipts.rules_path).expanduser()
        return p if p.is_absolute() else self.base_dir / p


def load(path: str | Path | None = None) -> Config:
    p = Path(path or DEFAULT_CONFIG_PATH).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"設定ファイルがありません: {p}（config.example.toml をコピーして作成）")
    data = tomllib.loads(p.read_text())
    return Config(
        freee=FreeeConfig(**data["freee"]),
        nyukin=NyukinConfig(**data.get("nyukin", {})),
        receipts=ReceiptsConfig(**data.get("receipts", {})),
        base_dir=p.parent,
    )

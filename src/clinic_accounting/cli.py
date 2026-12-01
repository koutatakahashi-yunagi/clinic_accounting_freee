"""clinic-accounting コマンド。既定はすべてドライラン（freee へは読み取りのみ）。"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import config as config_mod
from . import nyukin, receipts, zengin
from .freee_client import FreeeClient, OAuthCredentials, TokenStore, authorize_url, exchange_code


def _load_config(args: argparse.Namespace) -> config_mod.Config:
    return config_mod.load(args.config or os.environ.get("CLINIC_ACCOUNTING_CONFIG"))


def _client(cfg: config_mod.Config) -> FreeeClient:
    return FreeeClient(cfg.freee.company_id, TokenStore(cfg.freee.token_path))


def cmd_auth(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    creds = OAuthCredentials()
    print("1. 次の URL をブラウザで開き、事業所「夕凪在宅診療所」を選んで許可してください:\n")
    print("   " + authorize_url(creds.client_id) + "\n")
    code = input("2. 表示された認可コードを貼り付けて Enter: ").strip()
    exchange_code(creds, code, TokenStore(cfg.freee.token_path))
    me = _client(cfg).get("/api/1/users/me", companies="true")
    print(f"認証しました: {me['user'].get('email', '')}")
    return 0


def cmd_nyukin(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    zf = zengin.parse(sys.stdin.buffer.read() if args.file == "-" else Path(args.file).expanduser().read_bytes())
    api = _client(cfg)
    plan = nyukin.build_plan(api, cfg, zf)
    print(nyukin.format_plan(plan))
    if not args.apply:
        return 0 if (plan.can_apply or plan.existing_deal) else 1
    if not plan.can_apply:
        print("\n登録しませんでした。", file=sys.stderr)
        return 1
    deal = nyukin.apply_plan(api, cfg, plan)
    print(f"\n登録しました: https://secure.freee.co.jp/deals#deal_id={deal['id']}")
    return 0


def cmd_receipts(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    api = _client(cfg)
    items = receipts.build_items(api, cfg)
    print(receipts.format_items(items))
    if not args.apply:
        return 0
    created = receipts.apply_items(api, cfg, items)
    print(f"\n{len(created)}件を登録しました")
    for item, deal in created:
        print(f"  {item.issue_date} {item.amount:,}円 {item.partner_name} → https://secure.freee.co.jp/deals#deal_id={deal['id']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="clinic-accounting", description="夕凪在宅診療所 freee 会計自動化")
    p.add_argument("--config", help=f"設定ファイル（既定: $CLINIC_ACCOUNTING_CONFIG または {config_mod.DEFAULT_CONFIG_PATH}）")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("auth", help="freee の OAuth 認証（初回・トークン失効時）").set_defaults(func=cmd_auth)

    n = sub.add_parser("nyukin", help="全銀協の口座振替結果データから入金消込用の収入取引を作る")
    n.add_argument("file", help="振替結果データ（- で標準入力）")
    n.add_argument("--apply", action="store_true", help="freee に登録する（指定しなければドライラン）")
    n.set_defaults(func=cmd_nyukin)

    r = sub.add_parser("receipts", help="ファイルボックスの未登録証憑から支出取引を作る")
    r.add_argument("--apply", action="store_true", help="status=自動登録 のものを freee に登録する")
    r.set_defaults(func=cmd_receipts)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except (RuntimeError, FileNotFoundError, KeyError, ValueError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

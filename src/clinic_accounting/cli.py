"""clinic-accounting コマンド。既定はすべてドライラン（freee へは読み取りのみ）。"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import webbrowser
from pathlib import Path

from . import config as config_mod
from . import nyukin, receipt_fill, receipts, zengin
from .freee_client import FreeeClient, FreeeError, OAuthCredentials, TokenStore, authorize_url, exchange_code


def _load_config(args: argparse.Namespace) -> config_mod.Config:
    return config_mod.load(args.config or os.environ.get("CLINIC_ACCOUNTING_CONFIG"))


def _client(cfg: config_mod.Config) -> FreeeClient:
    return FreeeClient(cfg.freee.company_id, TokenStore(cfg.freee.token_path))


def cmd_setup(args: argparse.Namespace) -> int:
    """Client ID / Secret の保存 → ブラウザで許可 → 認可コード入力 → 接続確認 までを対話で行う。"""
    cfg = _load_config(args)
    store = TokenStore(cfg.freee.token_path)
    cred_path = store.credentials_path

    try:
        if args.reset:
            raise RuntimeError
        creds = OAuthCredentials(cred_path)
        print(f"保存済みの freee アプリ情報を使います（{cred_path}）")
    except RuntimeError:
        print("【1/3】freee アプリの Client ID と Client Secret を入力してください")
        print("       （freee アプリストア開発者ページ → 作成したアプリ → 基本情報 に表示されています）\n")
        client_id = input("  Client ID     : ").strip()
        client_secret = getpass.getpass("  Client Secret （入力しても画面には表示されません）: ").strip()
        if not client_id or not client_secret:
            print("入力が空のため中止しました。", file=sys.stderr)
            return 1
        OAuthCredentials.save(cred_path, client_id, client_secret)
        creds = OAuthCredentials(cred_path)
        print(f"  → 保存しました（{cred_path}、本人のみ読み取り可）\n")

    url = authorize_url(creds.client_id)
    print("【2/3】ブラウザで freee の許可画面を開きます。")
    print("       事業所「夕凪在宅診療所」を選んで「許可する」を押すと、認可コードが表示されます。")
    print(f"       開かない場合はこの URL をブラウザに貼り付けてください:\n       {url}\n")
    webbrowser.open(url)
    code = input("  表示された認可コードを貼り付けて Enter: ").strip()
    if not code:
        print("認可コードが空のため中止しました。", file=sys.stderr)
        return 1
    try:
        exchange_code(creds, code, store)
    except FreeeError as e:
        if "invalid_grant" in e.body or "invalid_client" in e.body:
            print(
                "\n✖ freee が認可コードを受け付けませんでした。よくある原因:\n"
                "  ・認可コードの期限切れ（表示から10分）または同じコードの再利用 → setup をやり直す\n"
                "  ・Client Secret の貼り間違い → `clinic-accounting setup --reset` で入れ直す\n"
                "  ・アプリのコールバックURLが urn:ietf:wg:oauth:2.0:oob になっていない",
                file=sys.stderr,
            )
            return 1
        raise

    print("\n【3/3】接続を確認します…")
    me = _client(cfg).get("/api/1/users/me", companies="true")["user"]
    ids = {c["id"]: c.get("display_name") or c.get("name") for c in me.get("companies", [])}
    if cfg.freee.company_id not in ids:
        print(f"  ✖ 設定の事業所ID {cfg.freee.company_id} にアクセスできません（許可された事業所: {ids}）", file=sys.stderr)
        return 1
    print(f"  ✔ 接続できました: {ids[cfg.freee.company_id]}（{me.get('email', '')}）")
    print("\nセットアップ完了です。試しに `clinic-accounting receipts` を実行してみてください（読み取りだけです）。")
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
    if args.export is not None:
        out = receipt_fill.export_incomplete(api, items, args.export or receipt_fill.DEFAULT_EXPORT_DIR)
        n = sum(1 for i in items if i.status == receipts.INCOMPLETE)
        print(f"\nOCR未完了の証憑 {n}件を取り出しました: {out}（一覧: {out / receipt_fill.MANIFEST}）")
        print("読み取った内容を JSON にまとめ、`clinic-accounting fill <JSON>` で freee に書き戻してください。")
    if not args.apply:
        return 0
    created = receipts.apply_items(api, cfg, items)
    print(f"\n{len(created)}件を登録しました")
    for item, deal in created:
        print(f"  {item.issue_date} {item.amount:,}円 {item.partner_name} → https://secure.freee.co.jp/deals#deal_id={deal['id']}")
    return 0


def cmd_fill(args: argparse.Namespace) -> int:
    cfg = _load_config(args)
    entries = receipt_fill.load_entries(args.file)
    for e in entries:
        e.validate()
    print(receipt_fill.format_entries(entries))
    bad = [e for e in entries if e.errors]
    if not args.apply:
        print("\n（ドライラン）--apply で ✔ のものを freee に書き戻します")
        return 1 if bad else 0
    done = receipt_fill.apply_entries(_client(cfg), entries)
    print(f"\n{len(done)}件を freee に書き戻しました" + (f"（{len(bad)}件はエラーのため未更新）" if bad else ""))
    if not args.keep_files:
        removed = receipt_fill.cleanup_exported(done, args.export_dir or receipt_fill.DEFAULT_EXPORT_DIR)
        if removed:
            print(f"手元に取り出した証憑ファイル {removed}件を削除しました")
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="clinic-accounting", description="夕凪在宅診療所 freee 会計自動化")
    p.add_argument("--config", help=f"設定ファイル（既定: $CLINIC_ACCOUNTING_CONFIG または {config_mod.DEFAULT_CONFIG_PATH}）")
    sub = p.add_subparsers(dest="cmd", required=True)

    for name in ("setup", "auth"):
        s = sub.add_parser(name, help="初回セットアップ（アプリ情報の保存と freee の認証）。トークン失効時も再実行")
        s.add_argument("--reset", action="store_true", help="保存済みの Client ID / Secret を入れ直す")
        s.set_defaults(func=cmd_setup)

    n = sub.add_parser("nyukin", help="全銀協の口座振替結果データから入金消込用の収入取引を作る")
    n.add_argument("file", help="振替結果データ（- で標準入力）")
    n.add_argument("--apply", action="store_true", help="freee に登録する（指定しなければドライラン）")
    n.set_defaults(func=cmd_nyukin)

    r = sub.add_parser("receipts", help="ファイルボックスの未登録証憑から支出取引を作る")
    r.add_argument("--apply", action="store_true", help="status=自動登録 のものを freee に登録する")
    r.add_argument(
        "--export",
        nargs="?",
        const="",
        metavar="DIR",
        help=f"OCR未完了の証憑ファイルを取り出す（既定: {receipt_fill.DEFAULT_EXPORT_DIR}）",
    )
    r.set_defaults(func=cmd_receipts)

    f = sub.add_parser("fill", help="読み取った発行元・日付・金額（JSON）を freee の証憑に書き戻す")
    f.add_argument("file", help="fill 用 JSON（README 参照）")
    f.add_argument("--apply", action="store_true", help="freee に書き戻す（指定しなければ検証のみ）")
    f.add_argument("--keep-files", action="store_true", help="書き戻し後も取り出したファイルを残す")
    f.add_argument("--export-dir", help="export 先フォルダ（既定と違う場所に取り出した場合）")
    f.set_defaults(func=cmd_fill)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except (FreeeError, RuntimeError, FileNotFoundError, KeyError, ValueError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

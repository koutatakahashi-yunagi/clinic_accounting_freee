# clinic_accounting_freee

夕凪在宅診療所の freee 会計まわりの自動化ツールです。院内業務の自動化リポジトリ（YunagiHomeCare）とは分けて、会計処理だけをここで管理します。

| コマンド | やること |
|---|---|
| `clinic-accounting nyukin <振替結果データ>` | 口座振替（患者の自己負担分）の振替結果データから、入金消込用の収入取引を作る |
| `clinic-accounting receipts` | ファイルボックスの未登録証憑から、勘定科目を推定して支出取引を作る |

**どのコマンドも既定はドライラン**です（freee からの読み取りだけ）。`--apply` を付けたときだけ freee に取引を登録します。自動で登録した取引にはメモタグ `clinic_accounting_freee` が付きます。

## 口座振替の入金消込（`nyukin`）

はまぎんビジネスコネクトから取得した全銀協フォーマット（120バイト固定長）の**振替結果データ**を読み、これまでの手作業の記帳（2026年10月の浜銀ファイナンス分）と同じ形の取引を作ります。

```
収入取引  取引先: 浜銀ファイナンス  発生日: 引落日  支払期日: 入金日  未決済
  売上高   非課売上      +振替済の総額     「患者負担分 口座振替 11/27引落 43件」
  外注費   課対仕入10%   −口座振替手数料   （控除行）
  → 取引金額 = 入金額
```

- 手数料は、口座の入金明細（摘要に `ﾊﾏｷﾞﾝﾌｱｲﾅﾝｽ`）が届いていれば「総額 − 入金額」で確定します。入金前は `fee_per_item`（1件あたりの手数料）が設定されていれば見込み額で作ります。どちらも無ければ登録しません（入金後にもう一度実行してください）。
- 取引は**未決済**で登録します。入金明細は freee の「自動で経理」で、この取引への消込として1クリックで処理します。
- 同じ取引先・同じ総額の取引が引落日の前後5日にあれば、登録済みとしてスキップします（同じファイルを2回実行しても二重登録になりません）。
- 振替不能（資金不足・取引なし等）の患者は画面に一覧を出すだけです。未収として別途対応してください。
- トレーラ（合計レコード）と明細の件数・金額が1円でも合わない場合や、振替結果が入っていない依頼データの場合は止まります。
- **患者単位の情報（患者ID・氏名・金額内訳）は freee に送りません。**freee に入るのは総額・件数・手数料だけです。

```bash
clinic-accounting nyukin ~/Downloads/mb3001_xxxx.txt          # 内容を確認
clinic-accounting nyukin ~/Downloads/mb3001_xxxx.txt --apply  # 登録
```

## 証憑からの自動仕訳（`receipts`）

GAS（YunagiHomeCare `gas/Code.gs`）がメールで freee に送ったレシート・請求書のうち、取引が未登録のものを対象にします。

1. freee 上の取引先名・日付・金額を [`receipt_rules.toml`](receipt_rules.toml) のルールで分類（上から順に、取引先名の部分一致）
2. 同額の支出取引が前後3日にあれば「重複」としてスキップ（カード明細から「自動で経理」で登録済みのもの等）
3. `--apply` で「自動登録」に分類されたものだけ、証憑を添付した支出取引として登録

| 分類 | 意味 |
|---|---|
| 自動登録 | ルールに一致。`--apply` で登録される |
| 要確認 | ルールに一致したが人の判断が要る（軽減税率・切手の税区分・家賃と電気代の合算など） |
| ルールなし | 一致するルールが無い。必要なら `receipt_rules.toml` に追加 |
| OCR未完了 | freee 上で取引先・日付・金額が空 |
| 重複 | 同額の取引が既にある |
| 対象外 | 収入側の書類（国保連・支払基金の通知など）や借入返済 |

決済口座がルールで決まらないものは**未決済**で登録します。カード・銀行払いは「自動で経理」で消込、現金・立替・事業主借の支払いは freee 上で決済を登録してください。

### 空欄の証憑の読み取り（`receipts --export` → `fill`）

メールで取り込んだ証憑は freee が自動で読み取らないため、取引先・日付・金額が空のまま残ります（2026-12-01 時点の未登録証憑はすべてこの状態でした）。件数が多くないので、**Claude Code のチャットで Claude が PDF を読んで埋める**運用にしています（API キー不要）。

チャットで「証憑を読み取って」と頼めば、Claude が [CLAUDE.md](CLAUDE.md) の手順で次を行います:

```bash
clinic-accounting receipts --export        # 空欄の証憑を ~/.cache/clinic_accounting_freee/receipts/ に取り出す（本人のみ読み取り可）
# → Claude が各ファイルを読み、fill 用 JSON を作る
clinic-accounting fill fill.json           # 検証だけ（ドライラン）
clinic-accounting fill fill.json --apply   # freee の証憑に書き戻し、取り出したファイルを削除
clinic-accounting receipts                 # いつもどおり分類（以後は通常の流れ）
```

fill 用 JSON の形:

```json
{"entries": [
  {"receipt_id": 530321015, "partner_name": "ダイソー ミスターマックス湘南藤沢店", "issue_date": "2026-11-25",
   "amount": 440, "document_type": "receipt", "invoice_registration_number": "T7240001022681",
   "note": "クレジット払い"}
]}
```

- `amount` は税込の円（外貨の請求書は記載の円換算額）。`document_type` は `receipt` / `invoice` / `other`。登録番号（T+13桁）があれば適格請求書として登録します。`note` は確認用のメモで freee には送りません。
- 発行元が当院（宛名）になっている、日付の形式が違う、金額が整数でない、などは検証で止まり、そのエントリは書き戻しません。

## 初回セットアップ

1. **インストール**（Python 3.11 以上。Hermes の venv の Python でOK）:
   ```bash
   cd ~/clinic_accounting_freee
   ~/.hermes/hermes-agent/venv/bin/python3 -m venv .venv
   .venv/bin/pip install -e '.[dev]'
   ```
2. **設定ファイル**: `config.example.toml` を `~/.config/clinic_accounting_freee/config.toml` にコピーし、`company_id` と `deposit_walletable` を設定
3. **freee アプリを作る**（ブラウザで1回だけ）: [アプリ管理](https://app.secure.freee.co.jp/developers/applications) →「新規追加」
   - アプリ名: `clinic_accounting_freee`（自由）、タイプ: **プライベート**
   - 作成後の「基本情報」で、コールバックURL が `urn:ietf:wg:oauth:2.0:oob` になっていることを確認
   - 「権限設定」で freee会計 の 取引・口座明細・ファイルボックス・勘定科目・税区分・口座・取引先・メモタグ を参照・更新できるようにして保存
4. **セットアップを実行**:
   ```bash
   ~/clinic_accounting_freee/.venv/bin/clinic-accounting setup
   ```
   画面の案内どおりに Client ID → Client Secret（入力は表示されません）→ ブラウザで「許可する」→ 認可コード を貼り付けると、接続確認まで行います。
   アプリ情報は `~/.config/clinic_accounting_freee/credentials.json`、トークンは同じフォルダの `token.json`（どちらも本人のみ読み取り可）に保存され、以後は自動で更新されます。
   90日以上使わずに認証が切れたときは、もう一度 `setup` を実行してください（アプリ情報の再入力は不要）。

## 開発

```bash
.venv/bin/python -m pytest
```

テストは架空のデータと freee API のフェイクだけで動きます。実在の患者データ・振替結果ファイル・トークンはコミットしないでください（`.gitignore` で除外済み）。

```
src/clinic_accounting/
  cli.py           コマンド
  freee_client.py  freee API（OAuth・リトライ・ページング）
  masters.py       科目・税区分・口座・取引先・メモタグの 名前→ID 解決
  zengin.py        全銀協フォーマットのパーサ（YunagiHomeCare の zengin_nyukin_to_sheet.py から移植）
  nyukin.py        口座振替の入金消込
  receipts.py      証憑の分類と支出取引の作成
receipt_rules.toml 証憑の分類ルール
```

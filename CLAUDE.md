# clinic_accounting_freee — Claude 向け作業ルール

夕凪在宅診療所の freee 会計自動化。全体は [README.md](README.md)。コマンドは `~/clinic_accounting_freee/.venv/bin/clinic-accounting`。

## 共通ルール
- freee への書き込み（`--apply`）は、ドライランの結果を先生に見せて了承を得てから。
- 振替結果データ・証憑ファイル・トークン・設定（`~/.config/clinic_accounting_freee/`）はリポジトリに入れない。
- 患者単位の情報（患者ID・氏名・患者ごとの金額）は freee の取引に書かない。チャットでも必要最小限に。
- テストは架空データのみ: `.venv/bin/python -m pytest`

## 「証憑を読み取って」と頼まれたら
1. `clinic-accounting receipts --export` を実行。OCR未完了の証憑が `~/.cache/clinic_accounting_freee/receipts/` に取り出され、`manifest.json` に一覧が出る。
2. manifest の各 `file` を Read で開いて読み、次を決める:
   - `partner_name`: **発行元**（宛名の「夕凪在宅診療所」「高橋幸大」ではない）。店舗名まで書いてあればそのまま。
   - `issue_date`: 発行日・利用日（`YYYY-MM-DD`、和暦は西暦に）。請求書は発行日、レシートは購入日。
   - `amount`: **税込の支払総額（円の整数）**。外貨の請求書は記載の円換算額（例: Anthropic の「JCT amount in JPY」）。
   - `document_type`: 領収書・レシート=`receipt`、請求書・納付書=`invoice`、通知書など=`other`。
   - `invoice_registration_number`: T+13桁の登録番号があれば。
   - `note`: 判断に迷った点・税区分のヒント（軽減税率8%の品目、家賃と電気代の合算、収入側の書類 など）。
3. 結果を `~/.cache/clinic_accounting_freee/receipts/fill.json` に書き、`clinic-accounting fill <そのファイル>` で検証。
4. 一覧（発行元・日付・金額・メモ）を先生に提示し、了承を得てから `--apply`。読めなかった・自信のないものは入れずに理由を伝える。
5. `clinic-accounting receipts` で分類結果を見せ、「自動登録」を取引にするかは別途確認してから `receipts --apply`。
6. 分類で「ルールなし」が出たら、`receipt_rules.toml` へのルール追加を提案する。

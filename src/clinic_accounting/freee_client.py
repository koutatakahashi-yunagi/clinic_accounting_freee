"""freee会計 API クライアント（標準ライブラリのみ）。

認証は OAuth2 認可コードフロー。トークンは token_path に保存し、期限切れ前に自動でリフレッシュする。
freee のリフレッシュトークンは使い捨て（ローテーション）なので、リフレッシュのたびに必ず保存し直す。
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

API_BASE = "https://api.freee.co.jp"
AUTHORIZE_URL = "https://accounts.secure.freee.co.jp/public_api/authorize"
TOKEN_URL = "https://accounts.secure.freee.co.jp/public_api/token"
OOB_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"


class FreeeError(RuntimeError):
    def __init__(self, status: int, body: str, method: str, path: str):
        super().__init__(f"freee API {method} {path} -> HTTP {status}: {body[:500]}")
        self.status = status
        self.body = body


class OAuthCredentials:
    """freee アプリの client_id / client_secret。

    環境変数 FREEE_CLIENT_ID / FREEE_CLIENT_SECRET を優先し、無ければ credentials.json
    （`clinic-accounting setup` が権限600で保存する）から読む。設定ファイル・リポジトリには書かない。
    """

    def __init__(self, path: str | Path | None = None):
        saved: dict[str, str] = {}
        if path and Path(path).expanduser().exists():
            saved = json.loads(Path(path).expanduser().read_text())
        self.client_id = os.environ.get("FREEE_CLIENT_ID") or saved.get("client_id", "")
        self.client_secret = os.environ.get("FREEE_CLIENT_SECRET") or saved.get("client_secret", "")
        if not self.client_id or not self.client_secret:
            raise RuntimeError("freee アプリの Client ID / Secret が未設定です。`clinic-accounting setup` を実行してください。")

    @staticmethod
    def save(path: str | Path, client_id: str, client_secret: str) -> None:
        _write_private(Path(path).expanduser(), {"client_id": client_id.strip(), "client_secret": client_secret.strip()})


def _write_private(path: Path, data: dict[str, Any]) -> None:
    """権限600で原子的に書き込む。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.touch(mode=0o600)
    os.chmod(tmp, 0o600)
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(path)


def authorize_url(client_id: str, redirect_uri: str = OOB_REDIRECT_URI) -> str:
    q = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "prompt": "select_company",
        }
    )
    return f"{AUTHORIZE_URL}?{q}"


def _post_form(url: str, data: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=urllib.parse.urlencode(data).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as e:
        raise FreeeError(e.code, e.read().decode(errors="replace"), "POST", url) from None


class TokenStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    def load(self) -> dict[str, Any] | None:
        if not self.path.exists():
            return None
        return json.loads(self.path.read_text())

    def save(self, token: dict[str, Any]) -> None:
        token = dict(token)
        # freee のレスポンスの created_at を基準に失効時刻を計算（無ければ現在時刻）
        token["expires_at"] = int(token.get("created_at", time.time())) + int(token.get("expires_in", 21600))
        _write_private(self.path, token)

    @property
    def credentials_path(self) -> Path:
        return self.path.parent / "credentials.json"


def exchange_code(creds: OAuthCredentials, code: str, store: TokenStore, redirect_uri: str = OOB_REDIRECT_URI) -> None:
    token = _post_form(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "client_id": creds.client_id,
            "client_secret": creds.client_secret,
            "code": code.strip(),
            "redirect_uri": redirect_uri,
        },
    )
    store.save(token)


class FreeeClient:
    """会計 API の薄いラッパー。company_id はクエリ／ボディに自動で付与する。"""

    def __init__(self, company_id: int, store: TokenStore, creds: OAuthCredentials | None = None):
        self.company_id = company_id
        self.store = store
        self._creds = creds

    # ---- 認証 ---------------------------------------------------------------
    def _access_token(self) -> str:
        token = self.store.load()
        if not token:
            raise RuntimeError("freee のトークンがありません。`clinic-accounting auth` を実行してください。")
        if time.time() < token.get("expires_at", 0) - 300:
            return token["access_token"]
        creds = self._creds or OAuthCredentials(self.store.credentials_path)
        try:
            new = _post_form(
                TOKEN_URL,
                {
                    "grant_type": "refresh_token",
                    "client_id": creds.client_id,
                    "client_secret": creds.client_secret,
                    "refresh_token": token["refresh_token"],
                },
            )
        except FreeeError as e:
            if e.status in (400, 401):
                # リフレッシュトークンは発行後90日で失効する
                raise RuntimeError("freee の認証が切れています（90日以上未使用など）。`clinic-accounting setup` をもう一度実行してください。") from None
            raise
        self.store.save(new)
        return new["access_token"]

    # ---- HTTP ---------------------------------------------------------------
    def request(self, method: str, path: str, query: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> Any:
        query = {k: v for k, v in (query or {}).items() if v is not None}
        if method == "GET":
            query.setdefault("company_id", self.company_id)
        url = f"{API_BASE}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        data = None
        headers = {"Authorization": f"Bearer {self._access_token()}", "Accept": "application/json"}
        if body is not None:
            body = {"company_id": self.company_id, **body}
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"

        for attempt in range(4):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=60) as res:
                    raw = res.read()
                    return json.loads(raw) if raw else None
            except urllib.error.HTTPError as e:
                text = e.read().decode(errors="replace")
                if e.code == 429 or e.code >= 500:
                    if attempt < 3:
                        time.sleep(2 ** attempt * 2)
                        continue
                raise FreeeError(e.code, text, method, path) from None
        raise AssertionError("unreachable")

    def get(self, path: str, **query: Any) -> Any:
        return self.request("GET", path, query=query)

    def get_bytes(self, path: str, **query: Any) -> bytes:
        """証憑ファイルのダウンロードなど、JSON でないレスポンスを取得する。"""
        query = {"company_id": self.company_id, **query}
        req = urllib.request.Request(
            f"{API_BASE}{path}?{urllib.parse.urlencode(query)}",
            headers={"Authorization": f"Bearer {self._access_token()}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                return res.read()
        except urllib.error.HTTPError as e:
            raise FreeeError(e.code, e.read().decode(errors="replace"), "GET", path) from None

    def put(self, path: str, body: dict[str, Any]) -> Any:
        return self.request("PUT", path, body=body)

    def post(self, path: str, body: dict[str, Any]) -> Any:
        return self.request("POST", path, body=body)

    def get_all(self, path: str, key: str, limit: int = 100, **query: Any) -> list[dict[str, Any]]:
        """offset/limit でページングして全件取得する。"""
        out: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = self.get(path, offset=offset, limit=limit, **query)[key]
            out.extend(page)
            if len(page) < limit:
                return out
            offset += limit

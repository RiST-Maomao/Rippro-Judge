"""環境変数から読み込む設定。Render ではダッシュボード / render.yaml で設定する。"""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _normalize_db_url(url: str) -> str:
    # Render / Neon などは postgres:// や postgresql:// 形式の URL を渡してくるので
    # SQLAlchemy + psycopg3 用の形式に揃える。
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]
    return url


# Render 上で動いているか（Render が自動で RENDER=true を設定する）
ON_RENDER = _env("RENDER").lower() == "true"

if ON_RENDER and not _env("DATABASE_URL"):
    # Render のコンテナ内の SQLite は再起動のたびに消えるので、黙って使わず起動を止める。
    raise RuntimeError(
        "DATABASE_URL が設定されていません。Render の Environment に PostgreSQL の接続 URL を設定してください。"
    )
DATABASE_URL = _normalize_db_url(_env("DATABASE_URL", "sqlite:///./data/judge.db"))

SECRET_KEY = _env("SECRET_KEY")
if not SECRET_KEY:
    SECRET_KEY = "dev-insecure-secret-key"
    log.warning("SECRET_KEY が未設定です。本番環境では必ず設定してください。")

# 空のままだと管理画面にログインできない（無効）。
ADMIN_PASSWORD = _env("ADMIN_PASSWORD")

# --- メール（パスワードの再設定・メールアドレスの確認） ---
# Brevo（https://www.brevo.com/）の API キーと、Brevo に登録した送信元のアドレス。両方あるときだけメールを送る。
BREVO_API_KEY = _env("BREVO_API_KEY")
MAIL_FROM = _env("MAIL_FROM")
# メールに書くリンクの先頭。Render では自動で設定される（アクセスしてきた人が送る Host ヘッダーは信用しない）。
SITE_URL = (_env("SITE_URL") or _env("RENDER_EXTERNAL_URL") or "http://localhost:8000").rstrip("/")

# 利用規約とプライバシーポリシーに載せる問い合わせ先（メールアドレスや URL）。空なら、部員に連絡するよう書く。
CONTACT = _env("CONTACT")

# HTTPS で配信する本番環境では 1 にする（Cookie に Secure 属性を付ける）。
SESSION_HTTPS_ONLY = _env("SESSION_HTTPS_ONLY", "0") == "1"

# 0 にするとジャッジのワーカースレッドを起動しない（テスト用）。
JUDGE_ENABLED = _env("JUDGE_ENABLED", "1") == "1"

# --- C++ コンパイル設定 ---
CXX = _env("CXX", "g++")
# Dockerfile のプリコンパイル済みヘッダ生成と同じフラグである必要がある。
CXX_FLAGS = _env("CXX_FLAGS", "-std=gnu++23 -O2 -DONLINE_JUDGE").split()
CPP_LABEL = _env("CPP_LABEL", "C++ (GCC)")
CC = _env("CC", "gcc")
# 使える言語をカンマ区切りで限定する（例: "cpp,python"）。空なら入っている処理系すべて。
ENABLED_LANGUAGES = {s.strip() for s in _env("ENABLED_LANGUAGES").split(",") if s.strip()}
# bits/stdc++.h のプリコンパイル済みヘッダを置いたディレクトリ（-I で渡す）。
PCH_INCLUDE_DIR = _env("PCH_INCLUDE_DIR")
# 特別ジャッジで #include "testlib.h" できるようにするディレクトリ（Docker では /opt/testlib）
TESTLIB_DIR = _env("TESTLIB_DIR")

# --- サンドボックス設定 ---
# 提出コードを実行する Linux ユーザー名。アプリを root で動かしている場合のみ有効。
# 空なら同じユーザーで実行する（ローカル開発用）。
SANDBOX_USER = _env("SANDBOX_USER")
# インタラクティブ問題の判定プログラムを実行するユーザー（SANDBOX_USER を使うときだけ有効）。
# 提出コードと同時に動くので、テストケースを読まれないよう SANDBOX_USER とは別にする。
INTERACTOR_USER = _env("INTERACTOR_USER", "nobody")
COMPILE_TIMEOUT_SEC = float(_env("COMPILE_TIMEOUT_SEC", "60"))
# 実行時間は CPU 時間で判定する。壁時計時間の上限 = 制限時間 * この倍率 + 1 秒。
# Render 無料プラン(0.1 CPU)では CPU 割り当てが少ないため大きめにしておく。
WALL_TIME_FACTOR = float(_env("WALL_TIME_FACTOR", "10"))
MAX_OUTPUT_MB = int(_env("MAX_OUTPUT_MB", "64"))
MAX_SOURCE_BYTES = int(_env("MAX_SOURCE_BYTES", str(64 * 1024)))
# エディタの赤波線（サーバーでの構文チェック）。CPU が足りないときは 0 にして無効化できる。
SYNTAX_CHECK_ENABLED = _env("SYNTAX_CHECK_ENABLED", "1") == "1"

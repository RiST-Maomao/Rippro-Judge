# Rippro Judge

立命館大学 情報理工学部 プロジェクト団体 Rippro の新歓コンテスト・部内コンテスト用ジャッジシステム。

- 参加者: アカウント作成（メールアドレス＋パスワード）/ ログイン、チームの作成・招待コードでの参加、問題の閲覧、C++ の提出、提出結果の確認、順位表
- 作問者（管理者）: コンテスト時刻・ペナルティの設定、問題（点数・制限時間・メモリ制限・問題文）の作成、テストケースのアップロード、リジャッジ、チーム・アカウント管理（パスワード再設定など）
- 判定: **AC / WA / CE / RE / TLE / MLE**（＋内部エラー IE）

## 構成

| 項目 | 内容 |
|---|---|
| Web | Python 3.11+ / FastAPI / Jinja2（サーバー側描画） |
| DB | SQLAlchemy + Alembic（起動時に自動マイグレーション）。ローカルは SQLite、本番は PostgreSQL（`DATABASE_URL`） |
| ジャッジ | Web と同じプロセス内のスレッドで 1 件ずつ処理（`app/judge/`） |
| コンパイラ | `gcc:15.2.0` Docker イメージの `g++ -std=gnu++23 -O2` |
| デプロイ | Render（Docker・無料プラン）。`render.yaml` あり |

```
app/
  main.py            アプリ本体（起動時にテーブル作成・ジャッジ開始）
  config.py          環境変数による設定
  models.py          DB モデル（Contest / User / Team / Problem / Testcase / Submission）
  migrate.py         起動時のマイグレーション
  migrations/        Alembic のマイグレーション（スキーマを変えたら versions/ に追加）
  standings.py       順位表の計算
  testcase_upload.py テストケースファイルの対応付け
  judge/
    languages.py     提出言語の定義（言語追加はここ）
    sandbox.py       コンパイル・実行・リソース制限
    launcher.c       制限を掛けて実行し、CPU 時間・メモリを正確に測る小さなランチャー
    checker.py       出力の比較
    worker.py        ジャッジのキュー処理
  routes/            画面（public / auth / admin）
  templates/ static/
tests/
```

### 設計のポイント

- **提出キューは DB**: 提出は `status=WJ` で保存され、ワーカーが古い順に処理します。サーバーが再起動しても未ジャッジの提出は失われません。
- **テストケースも DB に保存**: Render 無料プランには永続ディスクが無いため。
- **アカウントとチーム**: 参加者は個人アカウントを作り、ホーム画面でチームを作成するか、チームメンバーから聞いた招待コードで参加します。提出はチーム単位で、誰が提出したかも記録します。チームを抜けられるのはコンテスト開始前だけです。
- **順位**: 合計点の降順 → タイムの昇順。タイム = 最後に AC した時刻 + ペナルティ（分）× AC した問題での誤答数。誤答は WA / RE / TLE / MLE で、CE はペナルティになりません。開始前・終了後の提出は順位表に反映されません。
- **MLE**: メモリ制限 + 32MB を仮想メモリの上限にし、実際の最大使用量（常駐メモリ）が制限を超えるか、メモリ確保に失敗したら MLE にします。
- **管理者は開始前でも問題閲覧・提出が可能**（テスト用チームで動作確認できる。開始前の提出は順位表に入りません）。

## テストケースの形式

問題の編集画面からアップロードします（複数ファイル・zip 可）。次のどれかの名前で入力と出力を対応付けます。

- `input1.txt` / `output1.txt`
- `sample.in` / `sample.out`（`.ans` も可）
- zip 内の `in/01.txt` / `out/01.txt`（AtCoder 形式）

出力は行末の空白と末尾の空行を無視して比較します。AC 以外が出たケースで打ち切ります。

## ローカルでの開発

ジャッジは Linux の機能（rlimit など）を使うため、Windows では **WSL** か **Docker** で動かしてください。

### WSL (Ubuntu) の場合

```bash
sudo apt install python3-venv g++
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
ADMIN_PASSWORD=admin uvicorn app.main:app --reload --port 8000
```

http://localhost:8000 を開き、フッターの「管理者ログイン」からパスワード `admin` でログインします。

テスト: `pytest`（g++ がある Linux ではジャッジのテストも実行されます）

### Docker の場合（本番と同じ環境）

```bash
docker build -t rippro-judge .
docker run --rm -p 8000:10000 -e ADMIN_PASSWORD=admin rippro-judge
```

## Render へのデプロイ（無料プラン）

1. GitHub にこのリポジトリを push する。
2. データベースを用意する（下記「DB について」）。
3. Render ダッシュボード → **New → Blueprint** → このリポジトリを選ぶ。`render.yaml` から Web サービスが作られる。
4. 入力を求められる環境変数を設定する:
   - `ADMIN_PASSWORD`: 管理画面のパスワード（推測されにくいもの）
   - `DATABASE_URL`: PostgreSQL の接続 URL
5. デプロイ後、`https://<サービス名>.onrender.com/admin/login` から問題を登録する。

### 環境変数

| 名前 | 既定値 | 説明 |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/judge.db` | `postgres://...` もそのまま使えます。Render 上で未設定だと起動しません（一時的な SQLite でデータが消えるのを防ぐため） |
| `SECRET_KEY` | (開発用の固定値) | セッション署名用。本番は必須（render.yaml で自動生成） |
| `ADMIN_PASSWORD` | 空（管理画面無効） | 管理者パスワード |
| `SESSION_HTTPS_ONLY` | `0` | 本番(HTTPS)は `1` |
| `SANDBOX_USER` | 空 | 提出コードを実行するユーザー（Docker では `judge`） |
| `CXX_FLAGS` | `-std=gnu++23 -O2 -DONLINE_JUDGE` | 変更する場合は Dockerfile の PCH 生成も同じフラグになる |
| `COMPILE_TIMEOUT_SEC` | `60` | コンパイルの CPU 時間上限 |
| `WALL_TIME_FACTOR` | `10` | 実行の壁時計時間上限 = 制限時間 × この値 + 1 秒 |

### DB について

- **Render の無料 PostgreSQL は作成から 30 日で失効**します。コンテストの直前に作れば 1 回分は使えます（`render.yaml` のコメント参照）。
- 継続して使うなら **Neon** などの外部の無料 PostgreSQL を推奨します。接続 URL を `DATABASE_URL` に入れるだけで動きます。
- テーブルは起動時に Alembic で自動作成・更新されます。スキーマを変えたら `app/migrations/versions/` に新しいマイグレーションを追加してください（既存の 0001, 0002 が参考になります）。

### 無料プランでの注意

- **15 分アクセスが無いとスリープ**し、復帰に 1 分ほどかかります。コンテスト開始の数分前にサイトを開いて起こしておいてください。
- **CPU が 0.1 個分しかない**ため、コンパイルに数秒〜十数秒かかります。`bits/stdc++.h` のプリコンパイル済みヘッダで短縮しています。
- 実行時間は CPU 時間で測るので、CPU の割り当てが少なくても判定は概ね公平ですが、壁時計時間は長くなります（`WALL_TIME_FACTOR`）。
- メモリは 512MB。メモリ制限を大きくしすぎないでください（既定 256MB）。
- 30 チーム程度の新歓コンテストを想定しています。提出が集中するとジャッジ待ちが長くなります。

## セキュリティ（提出コードの隔離）

Render のようなマネージド環境では isolate / nsjail など本格的なサンドボックスが使えないため、次の対策にとどまります。

- 提出コードは権限の無い `judge` ユーザーで、空の環境変数で実行（DB の接続情報などは読めない）
- CPU 時間・メモリ・出力サイズ・プロセス数を rlimit で制限、時間超過はプロセスグループごと kill
- 実行後に `judge` ユーザーの残存プロセスを全て kill

**ネットワークは遮断できません**。部内・新歓のような参加者が限られたコンテストでの利用を前提としています。外部公開の大規模コンテストに使う場合は、専用 VPS で isolate を使うなどの構成に変えてください。

## 今後の拡張候補

- 言語の追加（`app/judge/languages.py` に定義を追加し、Dockerfile にコンパイラを入れる）
- 順位表の凍結、クラリフィケーション
- チームの人数上限、パスワード再設定メール
- 複数コンテストの管理

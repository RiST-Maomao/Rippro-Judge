"""画面の一連の流れのテスト（ジャッジ自体は呼ばず、結果を直接書き込む）。"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import config
from app.db import SessionLocal
from app.main import app
from app.models import AC, CE, WA, Contest, Problem, Submission, Team, TeamMember, Testcase
from app.timeutil import to_input_value, utcnow


@pytest.fixture(scope="module")
def admin():
    with TestClient(app) as c:
        r = c.post("/admin/login", data={"password": "admin-pass"})
        assert r.status_code == 200 and "管理者としてログインしました" in r.text
        yield c


def user_client(email, name, password="pass1234"):
    c = TestClient(app)
    r = c.post("/register", data={"email": email, "name": name, "password": password})
    assert r.status_code == 200, r.text
    return c


def new_contest(admin, name, start_minutes=-10, visible=True, penalty=5) -> int:
    """コンテストを作成し、開始時刻（現在からの分）を設定して id を返す。"""
    r = admin.post("/admin/contests/new", data={"name": name})
    assert f"コンテスト「{name}」を作成しました" in r.text
    cid = int(str(r.url).rstrip("/").rsplit("/", 1)[1])
    set_contest(admin, cid, name, utcnow() + timedelta(minutes=start_minutes), visible=visible, penalty=penalty)
    return cid


def set_contest(admin, cid, name, start, visible=True, penalty=5):
    data = {"name": name, "start_at": to_input_value(start), "end_at": "",
            "registration_open": "on", "penalty_minutes": str(penalty)}
    if visible:
        data["visible"] = "on"
    r = admin.post(f"/admin/contests/{cid}", data=data)
    assert "保存しました" in r.text


def new_problem(admin, cid, label, title="問題", **extra) -> int:
    data = {"label": label, "title": title, "statement": "", "points": "100",
            "time_limit_ms": "2000", "memory_limit_mb": "256", **extra}
    r = admin.post(f"/admin/contests/{cid}/problems/new", data=data)
    assert r.status_code == 200 and title in r.text
    with SessionLocal() as db:
        return db.scalars(select(Problem.id).where(Problem.contest_id == cid, Problem.label == label)).one()


def create_team(client, cid, team_name) -> str:
    r = client.post(f"/contests/{cid}/team/create", data={"team_name": team_name})
    assert f"チーム「{team_name}」を作成しました" in r.text
    with SessionLocal() as db:
        return db.scalars(select(Team.join_code).where(Team.contest_id == cid, Team.name == team_name)).one()


def submit(client, pid, source="int main(){}", language="cpp"):
    return client.post("/submit", data={"problem_id": str(pid), "language": language, "source": source})


def test_full_flow(admin):
    cid = new_contest(admin, "新歓コンテスト")
    pid = new_problem(admin, cid, "A", "足し算", statement="$A+B$ を出力せよ")
    r = admin.post(f"/admin/problems/{pid}/testcases", files=[
        ("files", ("input1.txt", b"1 2\n")), ("files", ("output1.txt", b"3\n")),
    ])
    assert "1 個のテストケースを登録しました" in r.text

    # アカウント作成・重複・ログイン失敗
    alice = user_client("alice@example.com", "Alice")
    bob = user_client("bob@example.com", "Bob")
    carol = user_client("carol@example.com", "Carol")
    r = TestClient(app).post("/register", data={"email": "ALICE@example.com", "name": "x", "password": "xxxxxx"})
    assert r.status_code == 400  # 大文字小文字違いも重複
    r = TestClient(app).post("/register", data={"email": "not-an-email", "name": "x", "password": "xxxxxx"})
    assert r.status_code == 400
    r = TestClient(app).post("/login", data={"email": "alice@example.com", "password": "wrong"})
    assert r.status_code == 400
    c = TestClient(app)
    assert c.post("/login", data={"email": "Alice@Example.com", "password": "pass1234"}).status_code == 200

    # コンテスト一覧に表示される
    assert "新歓コンテスト" in alice.get("/").text

    # チーム未所属では提出できない
    assert "チームを作成するか" in submit(alice, pid).text

    # チーム作成と、招待コードでの参加
    code_a = create_team(alice, cid, "チームA")
    r = bob.post(f"/contests/{cid}/team/join", data={"join_code": code_a.lower()})  # 小文字でも参加できる
    assert "チーム「チームA」に参加しました" in r.text
    assert "Alice、Bob" in bob.get(f"/contests/{cid}").text
    r = carol.post(f"/contests/{cid}/team/join", data={"join_code": "WRONGCODE"})
    assert "招待コードが正しくありません" in r.text
    create_team(carol, cid, "チームB")
    r = carol.post(f"/contests/{cid}/team/create", data={"team_name": "チームC"})
    assert "既にチームに所属しています" in r.text
    # 開始後は抜けられない
    assert "抜けられません" in bob.post(f"/contests/{cid}/team/leave").text

    # 提出（提出者が記録される）
    for client in (alice, bob, carol, carol, carol):
        r = submit(client, pid)
        assert r.status_code == 200 and "提出 #" in r.text
    assert submit(alice, pid, source="  ").status_code == 400  # 空の提出は拒否

    with SessionLocal() as db:
        start = db.get(Contest, cid).start_at  # 分単位に丸められている
        subs = db.scalars(select(Submission).where(Submission.problem_id == pid).order_by(Submission.id)).all()
        assert len(subs) == 5
        assert subs[1].user.name == "Bob" and subs[1].team.name == "チームA"
        # チームA: 2 分 WA → 4 分 AC（ペナルティ 1 回 = 4:00 + 5:00 = 9:00）
        # チームB: 1 分 CE（ペナルティなし）→ 3 分 AC → 8 分 WA（AC 後なので無視）= 3:00
        plan = [(WA, 2), (AC, 4), (CE, 1), (AC, 3), (WA, 8)]
        for sub, (status, minute) in zip(subs, plan):
            sub.status = status
            sub.submitted_at = start + timedelta(minutes=minute)
        db.commit()
        carol_sub_id, alice_sub_id = subs[2].id, subs[0].id

    # 他チームの提出は見られない / 同じチームの提出は見られる
    assert alice.get(f"/submissions/{carol_sub_id}").status_code == 404
    assert admin.get(f"/submissions/{carol_sub_id}").status_code == 200
    assert "提出者: Alice" in bob.get(f"/submissions/{alice_sub_id}").text

    # 順位表: B (3:00) が A (4:00 + ペナルティ 5 分 = 9:00) より上
    html = alice.get(f"/contests/{cid}/standings").text.split("<tbody>", 1)[1]
    assert html.index("チームB") < html.index("チームA")
    assert "09:00" in html and "03:00" in html

    # ペナルティ 0 分なら A (4:00) と B (3:00) のまま
    set_contest(admin, cid, "新歓コンテスト", start, penalty=0)
    html = alice.get(f"/contests/{cid}/standings").text.split("<tbody>", 1)[1]
    assert "04:00" in html

    # 管理画面の各ページが表示できる
    for path in ("/admin", f"/admin/contests/{cid}", f"/admin/contests/{cid}/teams",
                 f"/admin/contests/{cid}/submissions", f"/admin/problems/{pid}", "/admin/users"):
        assert admin.get(path).status_code == 200, path
    assert "alice@example.com" in admin.get(f"/admin/contests/{cid}/teams").text
    assert "alice@example.com" in admin.get("/admin/users").text


def test_problems_hidden_before_start(admin):
    cid = new_contest(admin, "開始前のコンテスト", start_minutes=60)
    pid = new_problem(admin, cid, "A")
    dave = user_client("dave@example.com", "Dave")
    create_team(dave, cid, "チームD")
    assert "開始後に公開" in dave.get(f"/contests/{cid}/problems").text
    assert "開始後に公開" in dave.get(f"/problems/{pid}").text
    assert "提出できません" in submit(dave, pid).text
    assert admin.get(f"/contests/{cid}/problems").status_code == 200  # 管理者は見られる

    # 開始前ならチームを抜けられ、誰もいなくなったチームは削除される
    assert "チームを抜けました" in dave.post(f"/contests/{cid}/team/leave").text
    with SessionLocal() as db:
        assert db.scalars(select(Team).where(Team.name == "チームD")).first() is None
        assert db.scalars(select(TeamMember).where(TeamMember.contest_id == cid)).first() is None


def test_two_contests_at_once(admin):
    """2 つのコンテストを同時に開催し、チーム・問題・順位表が混ざらないこと。"""
    c1 = new_contest(admin, "新歓コンテスト 1 日目")
    c2 = new_contest(admin, "部内コンテスト")
    p1 = new_problem(admin, c1, "A", "一日目の問題")
    p2 = new_problem(admin, c2, "A", "部内の問題")
    frank = user_client("frank@example.com", "Frank")
    grace = user_client("grace@example.com", "Grace")

    # 同じ人がコンテストごとに別のチームに入れる。チーム名はコンテストが違えば同じでもよい
    code1 = create_team(frank, c1, "えんじ")
    create_team(frank, c2, "えんじ")
    # 別のコンテストの招待コードでは参加できない
    assert "招待コードが正しくありません" in grace.post(f"/contests/{c2}/team/join", data={"join_code": code1}).text
    assert "参加しました" in grace.post(f"/contests/{c1}/team/join", data={"join_code": code1}).text
    # grace は c2 のチームに入っていないので c2 には提出できない
    assert "チームを作成するか" in submit(grace, p2).text

    assert submit(frank, p1).status_code == 200 and submit(frank, p2).status_code == 200
    with SessionLocal() as db:
        teams = {t.contest_id: t.id for t in db.scalars(select(Team).where(Team.name == "えんじ"))}
        subs = db.scalars(select(Submission).where(Submission.problem_id.in_([p1, p2]))).all()
        assert {s.problem_id: s.team_id for s in subs} == {p1: teams[c1], p2: teams[c2]}

    # 問題一覧・順位表はコンテストごと
    assert "一日目の問題" in frank.get(f"/contests/{c1}/problems").text
    assert "部内の問題" not in frank.get(f"/contests/{c1}/problems").text
    s1 = frank.get(f"/contests/{c1}/standings").text.split("<tbody>", 1)[1]
    assert s1.count("えんじ") == 1 and "部内" not in s1

    # 公開中のコンテストが複数あると、旧 URL はコンテスト一覧へ
    r = frank.get("/standings", follow_redirects=False)
    assert r.headers["location"] == "/"


def test_hidden_contest(admin):
    cid = new_contest(admin, "準備中のコンテスト", visible=False)
    pid = new_problem(admin, cid, "A", "準備中の問題")
    henry = user_client("henry@example.com", "Henry")
    assert "準備中のコンテスト" not in henry.get("/").text
    assert henry.get(f"/contests/{cid}").status_code == 404
    assert henry.get(f"/problems/{pid}").status_code == 404
    assert henry.post(f"/contests/{cid}/team/create", data={"team_name": "x"}).status_code == 404
    # 管理者には見える（動作確認できる）
    assert "準備中のコンテスト" in admin.get("/").text
    assert "非公開" in admin.get(f"/contests/{cid}").text

    # 削除は確認のコンテスト名が一致したときだけ
    r = admin.post(f"/admin/contests/{cid}/delete", data={"confirm_name": "違う名前"})
    assert "一致しない" in r.text
    r = admin.post(f"/admin/contests/{cid}/delete", data={"confirm_name": "準備中のコンテスト"})
    assert "削除しました" in r.text
    with SessionLocal() as db:
        assert db.get(Contest, cid) is None and db.get(Problem, pid) is None


def test_admin_pages_require_login():
    c = TestClient(app)
    r = c.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"


def test_head_root_for_health_probe():
    with TestClient(app) as c:
        assert c.head("/").status_code == 200


PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"
)


def test_samples_and_images(admin):
    cid = new_contest(admin, "画像のコンテスト", start_minutes=-1)
    pid = new_problem(admin, cid, "S", "図のある問題", statement="下の図を見よ。\n\n![図1](fig.png)")

    # 画面からサンプルを追加・ファイル名に sample を含むケースは自動でサンプル
    r = admin.post(f"/admin/problems/{pid}/samples", data={"input_text": "1 2", "output_text": "3"})
    assert "サンプル sample1 を追加しました" in r.text
    admin.post(f"/admin/problems/{pid}/testcases", files=[
        ("files", ("sample_2.in", b"5 5\n")), ("files", ("sample_2.out", b"10\n")),
        ("files", ("big.in", b"7 8\n")), ("files", ("big.out", b"15\n")),
    ])
    # 画像のアップロード（画像でないファイルと大きすぎる画像は拒否）
    r = admin.post(f"/admin/problems/{pid}/assets", files=[
        ("files", ("fig.png", PNG_1PX, "image/png")), ("files", ("evil.svg", b"<svg onload=alert(1)>", "image/svg+xml")),
        ("files", ("huge.png", PNG_1PX + bytes(2 * 1024 * 1024), "image/png")),
    ])
    assert "1 個の画像を登録しました" in r.text and "evil.svg" in r.text
    assert "huge.png: 2MB を超えるため登録できません" in r.text

    page = admin.get(f"/problems/{pid}").text
    assert f'src="/problems/{pid}/assets/fig.png"' in page
    assert "入力例 1" in page and "入力例 2" in page and "入力例 3" not in page  # big はサンプルではない
    assert 'data-copy-target="sample-input-1"' in page
    assert "15\n" not in page  # 隠しケースの出力は見えない
    assert "編集画面に戻る" in page  # 管理者には編集画面に戻るボタン
    img = admin.get(f"/problems/{pid}/assets/fig.png")
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"

    # 参加者には編集ボタンが出ない。開始前は画像も見えない
    erin = user_client("erin@example.com", "Erin")
    assert "編集画面に戻る" not in erin.get(f"/problems/{pid}").text
    set_contest(admin, cid, "画像のコンテスト", utcnow() + timedelta(hours=1))
    assert erin.get(f"/problems/{pid}/assets/fig.png").status_code == 404

    # サンプルから外すと問題ページから消える
    with SessionLocal() as db:
        case_id = db.scalars(select(Testcase.id).where(Testcase.problem_id == pid, Testcase.name == "sample1")).one()
    admin.post(f"/admin/problems/{pid}/testcases/{case_id}/toggle_sample")
    assert "入力例 2" not in admin.get(f"/problems/{pid}").text


def test_submit_by_file(admin):
    cid = new_contest(admin, "ファイル提出")
    pid = new_problem(admin, cid, "A")
    gina = user_client("gina@example.com", "Gina")
    create_team(gina, cid, "ファイルチーム")

    def send(data):
        return gina.post(
            "/submit", data={"problem_id": str(pid), "language": "cpp"}, files={"source_file": ("main.cpp", data)},
        )

    # 先頭の BOM と改行コードは整えて保存する
    assert "/submissions/" in str(send(b"\xef\xbb\xbfint main() {\r\n}\r\n").url)
    assert "ソースコードが大きすぎます" in send(b"/" * (config.MAX_SOURCE_BYTES + 1)).text
    with SessionLocal() as db:
        assert db.scalars(select(Submission.source).where(Submission.problem_id == pid)).all() == ["int main() {\n}\n"]


def test_api_requires_login():
    with TestClient(app) as c:
        assert c.post("/api/test", json={"problem_id": 1, "source": "x"}).status_code == 401
        assert c.post("/api/syntax-check", json={"source": "x"}).status_code == 401


def test_judge_mode_and_large_samples(admin):
    cid = new_contest(admin, "判定方法のコンテスト", start_minutes=-1)
    base = {"label": "F", "title": "割り算", "statement": "", "points": "100",
            "time_limit_ms": "2000", "memory_limit_mb": "256"}
    pid = new_problem(admin, cid, "F", "割り算", judge_mode="float", float_tolerance="1e-9")
    with SessionLocal() as db:
        p = db.get(Problem, pid)
        assert (p.judge_mode, p.float_tolerance) == ("float", 1e-9)
    page = admin.get(f"/problems/{p.id}").text
    assert "相対誤差が 1e-09 以下なら正解" in page

    # 特別ジャッジは判定プログラムが必須
    r = admin.post(f"/admin/problems/{p.id}", data={**base, "judge_mode": "special", "checker_source": ""})
    assert "判定プログラムを入力してください" in r.text

    # 大きいサンプルは先頭だけ表示し、全文はダウンロードできる
    big_in = "200000\n" + "\n".join(str(i) for i in range(200000)) + "\n"
    admin.post(f"/admin/problems/{p.id}/testcases", files=[
        ("files", ("sample_big.in", big_in.encode())), ("files", ("sample_big.out", b"42\n")),
        ("files", ("secret.in", b"1\n")), ("files", ("secret.out", b"2\n")),
    ])
    page = admin.get(f"/problems/{p.id}").text
    assert "全 200001 行" in page and "全部コピー" in page and "199999" not in page
    with SessionLocal() as db:
        cases = {c.name: c.id for c in db.scalars(select(Testcase).where(Testcase.problem_id == p.id))}
    r = admin.get(f"/problems/{p.id}/samples/{cases['sample_big']}/input.txt")
    assert r.status_code == 200 and r.text == big_in
    # サンプルでないケースはダウンロードできない
    assert admin.get(f"/problems/{p.id}/samples/{cases['secret']}/input.txt").status_code == 404
    # 管理画面でも大きいサンプルは編集欄を出さない
    assert "ここでは編集できません" in admin.get(f"/admin/problems/{p.id}").text

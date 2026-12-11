"""画面の一連の流れのテスト（ジャッジ自体は呼ばず、結果を直接書き込む）。"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
from app.main import app
from app.models import AC, CE, WA, Contest, Problem, Submission, Team, User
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


def create_team(client, team_name) -> str:
    r = client.post("/team/create", data={"team_name": team_name})
    assert f"チーム「{team_name}」を作成しました" in r.text
    with SessionLocal() as db:
        return db.scalars(select(Team.join_code).where(Team.name == team_name)).one()


def test_full_flow(admin):
    # コンテスト時間を設定（10 分前に開始、ペナルティ 5 分）
    start = utcnow() - timedelta(minutes=10)
    r = admin.post("/admin/contest", data={
        "name": "新歓コンテスト", "start_at": to_input_value(start), "end_at": "",
        "registration_open": "on", "penalty_minutes": "5",
    })
    assert "保存しました" in r.text

    # 問題とテストケース
    r = admin.post("/admin/problems/new", data={
        "label": "A", "title": "足し算", "statement": "$A+B$ を出力せよ", "points": "100",
        "time_limit_ms": "2000", "memory_limit_mb": "256",
    })
    assert r.status_code == 200 and "足し算" in r.text
    with SessionLocal() as db:
        problem = db.scalars(select(Problem).where(Problem.label == "A")).one()
    r = admin.post(f"/admin/problems/{problem.id}/testcases", files=[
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

    # チーム未所属では提出できない
    r = alice.post("/submit", data={"problem_id": str(problem.id), "language": "cpp", "source": "int main(){}"})
    assert "チームを作成するか" in r.text

    # チーム作成と、招待コードでの参加
    code_a = create_team(alice, "チームA")
    r = bob.post("/team/join", data={"join_code": code_a.lower()})  # 小文字でも参加できる
    assert "チーム「チームA」に参加しました" in r.text
    assert "Alice、Bob" in bob.get("/").text
    r = carol.post("/team/join", data={"join_code": "WRONGCODE"})
    assert "招待コードが正しくありません" in r.text
    create_team(carol, "チームB")
    r = carol.post("/team/create", data={"team_name": "チームC"})
    assert "既にチームに所属しています" in r.text
    # 開始後は抜けられない
    r = bob.post("/team/leave")
    assert "抜けられません" in r.text

    # 提出（提出者が記録される）
    for client in (alice, bob, carol, carol, carol):
        r = client.post("/submit", data={"problem_id": str(problem.id), "language": "cpp", "source": "int main(){}"})
        assert r.status_code == 200 and "提出 #" in r.text
    r = alice.post("/submit", data={"problem_id": str(problem.id), "language": "cpp", "source": "  "})
    assert r.status_code == 400  # 空の提出は拒否

    with SessionLocal() as db:
        start = db.scalars(select(Contest)).first().start_at  # 分単位に丸められている
        subs = db.scalars(select(Submission).order_by(Submission.id)).all()
        assert len(subs) == 5
        assert subs[1].user.name == "Bob" and subs[1].team.name == "チームA"
        # チームA: 2 分 WA → 4 分 AC（ペナルティ 1 回 = 4:00 + 5:00 = 9:00）
        # チームB: 1 分 CE（ペナルティなし）→ 3 分 AC → 8 分 WA（AC 後なので無視）= 3:00
        plan = [(WA, 2), (AC, 4), (CE, 1), (AC, 3), (WA, 8)]
        for sub, (status, minute) in zip(subs, plan):
            sub.status = status
            sub.submitted_at = start + timedelta(minutes=minute)
        db.commit()
        carol_sub_id = subs[2].id

    # 他チームの提出は見られない / 同じチームの提出は見られる
    assert alice.get(f"/submissions/{carol_sub_id}").status_code == 404
    assert admin.get(f"/submissions/{carol_sub_id}").status_code == 200
    assert "提出者: Alice" in bob.get(f"/submissions/{subs[0].id}").text

    # 順位表: B (3:00) が A (4:00 + ペナルティ 5 分 = 9:00) より上
    html = alice.get("/standings").text.split("<tbody>", 1)[1]
    assert html.index("チームB") < html.index("チームA")
    assert "09:00" in html and "03:00" in html

    # ペナルティ 0 分なら A (4:00) と B (3:00) のまま
    admin.post("/admin/contest", data={
        "name": "新歓コンテスト", "start_at": to_input_value(start), "end_at": "",
        "registration_open": "on", "penalty_minutes": "0",
    })
    html = alice.get("/standings").text.split("<tbody>", 1)[1]
    assert "04:00" in html

    # 管理画面の各ページが表示できる
    for path in ("/admin", "/admin/teams", "/admin/submissions", f"/admin/problems/{problem.id}"):
        assert admin.get(path).status_code == 200
    assert "alice@example.com" in admin.get("/admin/teams").text


def test_problems_hidden_before_start(admin):
    with SessionLocal() as db:
        contest = db.scalars(select(Contest)).first()
        contest.start_at = utcnow() + timedelta(hours=1)
        db.commit()
    dave = user_client("dave@example.com", "Dave")
    create_team(dave, "チームD")
    r = dave.get("/problems")
    assert "開始後に公開" in r.text
    r = dave.post("/submit", data={"problem_id": "1", "language": "cpp", "source": "int main(){}"})
    assert "提出できません" in r.text
    assert admin.get("/problems").status_code == 200  # 管理者は見られる

    # 開始前ならチームを抜けられ、誰もいなくなったチームは削除される
    r = dave.post("/team/leave")
    assert "チームを抜けました" in r.text
    with SessionLocal() as db:
        assert db.scalars(select(Team).where(Team.name == "チームD")).first() is None
        assert db.scalars(select(User).where(User.email == "dave@example.com")).one().team_id is None


def test_admin_pages_require_login():
    c = TestClient(app)
    r = c.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"


def test_head_root_for_health_probe():
    with TestClient(app) as c:
        assert c.head("/").status_code == 200

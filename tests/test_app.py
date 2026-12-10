"""画面の一連の流れのテスト（ジャッジ自体は呼ばず、結果を直接書き込む）。"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
from app.main import app
from app.models import AC, WA, Contest, Problem, Submission
from app.timeutil import to_input_value, utcnow


@pytest.fixture(scope="module")
def admin():
    with TestClient(app) as c:
        r = c.post("/admin/login", data={"password": "admin-pass"})
        assert r.status_code == 200 and "管理者としてログインしました" in r.text
        yield c


def team_client(name, password="pass1234"):
    c = TestClient(app)
    r = c.post("/register", data={"name": name, "password": password})
    assert r.status_code == 200, r.text
    return c


def test_full_flow(admin):
    # コンテスト時間を設定（10 分前に開始）
    start = utcnow() - timedelta(minutes=10)
    r = admin.post("/admin/contest", data={
        "name": "新歓コンテスト", "start_at": to_input_value(start), "end_at": "",
        "registration_open": "on",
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

    # チーム登録・ログイン・重複チェック
    t1 = team_client("チームA")
    t2 = team_client("チームB")
    r = TestClient(app).post("/register", data={"name": "チームA", "password": "xxxx"})
    assert r.status_code == 400
    r = TestClient(app).post("/login", data={"name": "チームA", "password": "wrong"})
    assert r.status_code == 400

    # 問題が見えて提出できる
    assert "足し算" in t1.get("/problems").text
    r = t1.post("/submit", data={"problem_id": str(problem.id), "language": "cpp", "source": "int main(){}"})
    assert r.status_code == 200 and "提出 #" in r.text
    r = t2.post("/submit", data={"problem_id": str(problem.id), "language": "cpp", "source": "int main(){}"})
    r = t2.post("/submit", data={"problem_id": str(problem.id), "language": "cpp", "source": "int main(){}"})

    # 空の提出は拒否
    r = t1.post("/submit", data={"problem_id": str(problem.id), "language": "cpp", "source": "  "})
    assert r.status_code == 400

    # 他チームの提出は見られない
    with SessionLocal() as db:
        start = db.scalars(select(Contest)).first().start_at  # 分単位に丸められている
        subs = db.scalars(select(Submission).order_by(Submission.id)).all()
        assert len(subs) == 3
        # ジャッジ結果を書き込む: A は 1 回目で AC、B は WA → AC
        subs[0].status = AC
        subs[0].submitted_at = start + timedelta(minutes=5)
        subs[1].status = WA
        subs[1].submitted_at = start + timedelta(minutes=2)
        subs[2].status = AC
        subs[2].submitted_at = start + timedelta(minutes=3)
        db.commit()
        other_id = subs[1].id
    assert t1.get(f"/submissions/{other_id}").status_code == 404
    assert admin.get(f"/submissions/{other_id}").status_code == 200

    # 順位表: 同点なら最後の AC が早い B が上
    html = t1.get("/standings").text.split("<tbody>", 1)[1]
    assert html.index("チームB") < html.index("チームA")
    assert "05:00" in html and "03:00" in html

    # 管理画面の各ページが表示できる
    for path in ("/admin", "/admin/teams", "/admin/submissions", f"/admin/problems/{problem.id}"):
        assert admin.get(path).status_code == 200


def test_problems_hidden_before_start(admin):
    with SessionLocal() as db:
        contest = db.scalars(select(Contest)).first()
        contest.start_at = utcnow() + timedelta(hours=1)
        db.commit()
    t = team_client("チームC")
    r = t.get("/problems")
    assert "開始後に公開" in r.text
    r = t.post("/submit", data={"problem_id": "1", "language": "cpp", "source": "int main(){}"})
    assert "提出できません" in r.text
    assert admin.get("/problems").status_code == 200  # 管理者は見られる


def test_admin_pages_require_login():
    c = TestClient(app)
    r = c.get("/admin", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/admin/login"

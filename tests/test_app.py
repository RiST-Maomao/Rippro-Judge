"""画面の一連の流れのテスト（ジャッジ自体は呼ばず、結果を直接書き込む）。"""
import io
from base64 import b64decode
from datetime import timedelta
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import undefer_group

from app import config
from app.db import SessionLocal
from app.judge.codetest import TestOutcome
from app.main import app
from app.models import AC, CE, JUDGING, WA, WJ, Contest, Problem, Submission, Team, TeamMember, Testcase
from app.timeutil import to_input_value, utcnow


@pytest.fixture(scope="module")
def admin():
    with TestClient(app) as c:
        r = c.post("/admin/login", data={"password": "admin-pass"})
        assert r.status_code == 200 and "管理者としてログインしました" in r.text
        yield c


def user_client(email, name, password="pass1234"):
    c = TestClient(app)
    r = c.post("/register", data={"agree": "1", "email": email, "name": name, "password": password})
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
    r = admin.post(f"/admin/contests/{cid}", data=data)
    assert "保存しました" in r.text
    with SessionLocal() as db:  # 公開できる条件は test_publish_requires_ac_check で確かめるので、ここでは直接公開する
        db.get(Contest, cid).visible = visible
        db.commit()


def case(n, name, input="", output="", kind="case", **extra) -> dict[str, str]:
    """作問画面の、新しいテストケース（kind="sample" ならサンプル）1 件分の欄。"""
    return {f"{kind}-new{n}-{key}": value for key, value in {"name": name, "input": input, "output": output, **extra}.items()}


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
    r = admin.post(f"/admin/problems/{pid}", data=case(1, "handmade_0", "1 2", "3"))
    assert "テストケースを 1 件追加しました" in r.text

    # アカウント作成・重複・ログイン失敗
    alice = user_client("alice@example.com", "Alice")
    bob = user_client("bob@example.com", "Bob")
    carol = user_client("carol@example.com", "Carol")
    r = TestClient(app).post("/register", data={"agree": "1", "email": "ALICE@example.com", "name": "x", "password": "xxxxxx"})
    assert r.status_code == 400  # 大文字小文字違いも重複
    r = TestClient(app).post("/register", data={"agree": "1", "email": "not-an-email", "name": "x", "password": "xxxxxx"})
    assert r.status_code == 400
    r = TestClient(app).post("/login", data={"login": "alice@example.com", "password": "wrong"})
    assert r.status_code == 400
    c = TestClient(app)
    assert c.post("/login", data={"login": "Alice@Example.com", "password": "pass1234"}).status_code == 200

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
    assert r.headers["location"] == "/contests"


def test_hidden_contest(admin):
    cid = new_contest(admin, "準備中のコンテスト", visible=False)
    pid = new_problem(admin, cid, "A", "準備中の問題")
    henry = user_client("henry@example.com", "Henry")
    assert "準備中のコンテスト" not in henry.get("/").text + henry.get("/contests").text
    assert henry.get(f"/contests/{cid}").status_code == 404
    assert henry.get(f"/problems/{pid}").status_code == 404
    assert henry.post(f"/contests/{cid}/team/create", data={"team_name": "x"}).status_code == 404
    # 管理者には見える（動作確認できる）
    assert "準備中のコンテスト" in admin.get("/contests").text and "準備中のコンテスト" not in admin.get("/").text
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

    r = admin.post(f"/admin/problems/{pid}", data={
        **case(1, "sample1", "1 2", "3", kind="sample"), **case(2, "sample2", "5 5", "10", kind="sample"),
        **case(3, "big", "7 8", "15"),
    })
    assert "問題を保存しました" in r.text and 'value="sample1"' in r.text
    # 画像のアップロード（画像でないファイルか、大きすぎる画像が混ざっていたら何も保存しない）
    fig = ("images", ("fig.png", PNG_1PX, "image/png"))
    svg = ("images", ("evil.svg", b"<svg onload=alert(1)>", "image/svg+xml"))
    huge = ("images", ("huge.png", PNG_1PX + bytes(2 * 1024 * 1024), "image/png"))
    for bad in (svg, huge):
        r = admin.post(f"/admin/problems/{pid}", files=[fig, bad])
        assert bad[1][0] in r.text and admin.get(f"/problems/{pid}/assets/fig.png").status_code == 404
    r = admin.post(f"/admin/problems/{pid}", files=[fig])
    assert "1 個の画像を登録しました" in r.text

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
    admin.post(f"/admin/problems/{pid}", data={"unmake_sample": case_id})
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


def test_code_test_runs_only_samples(admin, monkeypatch):
    """「サンプルを全部試す」は、サンプルだけを名前の順に実行する。"""
    cid = new_contest(admin, "コードテストのコンテスト")
    pid = new_problem(admin, cid, "A", **case(1, "s10", "10", "1", kind="sample"), **case(2, "s2", "2", "1", kind="sample"),
                      **case(1, "s3", "3", "1"))
    ran = []

    def run_tests(lang, source, time_limit_ms, memory_limit_mb, cases, spec):
        ran.extend(cases)
        return TestOutcome(compile_ok=True)

    monkeypatch.setattr("app.routes.api.run_tests", run_tests)
    assert admin.post("/api/test", json={"problem_id": pid, "source": "x"}).json()["status"] == "ok"
    assert ran == [("s2.txt", b"2\n", b"1\n"), ("s10.txt", b"10\n", b"1\n")]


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
    admin.post(f"/admin/problems/{p.id}", data={**case(1, "sample_big", big_in, "42", kind="sample"), **case(2, "secret", "1", "2")})
    page = admin.get(f"/problems/{p.id}").text
    assert "全 200001 行" in page and "全部コピー" in page and "199999" not in page
    with SessionLocal() as db:
        cases = {c.name: c.id for c in db.scalars(select(Testcase).where(Testcase.problem_id == p.id))}
    r = admin.get(f"/problems/{p.id}/samples/{cases['sample_big']}/input.txt")
    assert r.status_code == 200 and r.text == big_in
    # サンプルでないケースはダウンロードできない
    assert admin.get(f"/problems/{p.id}/samples/{cases['secret']}/input.txt").status_code == 404
    # 作問画面でも、大きすぎるものは編集欄を出さない
    page = admin.get(f"/admin/problems/{p.id}").text
    assert "ここでは編集できないため、先頭だけ表示しています" in page and "199999" not in page


JSON = {"Accept": "application/json"}  # 作問画面の JavaScript からの保存


def cases_of(pid) -> dict[str, Testcase]:
    with SessionLocal() as db:
        query = select(Testcase).where(Testcase.problem_id == pid).options(undefer_group("data"))
        return {c.name: c for c in db.scalars(query)}


def test_create_problem_in_one_go(admin):
    """作成画面だけで、本文の各項目・画像・サンプル・テストケースをまとめて登録できる。"""
    cid = new_contest(admin, "一度に作るコンテスト", visible=False)
    page = admin.get(f"/admin/contests/{cid}/problems/new").text
    assert 'name="label" value="A"' in page  # 問題記号の候補
    for name in ("constraints", "input_format", "output_format", "images", "sample-new__N__-input", "case-new__N__-name"):
        assert f'name="{name}"' in page, name

    r = admin.post(f"/admin/contests/{cid}/problems/new", headers=JSON, data={
        "label": "A", "title": "部分列", "statement": "文字列 $S$ がある。\n\n![図](fig.png)",
        "constraints": "- $1 \\leq |S|$", "input_format": "```\n$S$\n```", "output_format": "答えを出力せよ。",
        **case(1, "sample1", "abc", "7", kind="sample", note="**7** 通りあります。"),
        **case(2, "sample9", kind="sample", note=""),  # テスト名のほかに何も書いていないサンプルは無視する
        **case(3, "sample2", "", "0", kind="sample", note=""),  # 入力の無いサンプル
        **case(4, "01", "aa", "2"),
    }, files=[("images", ("fig.png", PNG_1PX, "image/png"))])
    assert r.status_code == 200, r.text
    assert [m for _, m in r.json()["messages"]] == [
        "問題 A を作成しました。", "1 個の画像を登録しました。", "テストケースを 1 件追加しました。"]
    pid = int(r.json()["url"].rsplit("/", 1)[1])
    cases = cases_of(pid)
    assert cases.keys() == {"01", "sample1", "sample2"}
    assert (cases["sample1"].input_data, cases["sample1"].output_data) == (b"abc\n", b"7\n")
    assert cases["sample2"].input_data == b"" and not cases["01"].is_sample

    page = admin.get(f"/problems/{pid}").text
    order = [page.index(s) for s in (
        "<h2>問題文</h2>", "<h2>制約</h2>", "<h2>入力</h2>", "<h2>出力</h2>", "入力例 1", "<strong>7</strong> 通り", "入力例 2",
    )]
    assert order == sorted(order)
    assert f'src="/problems/{pid}/assets/fig.png"' in page and '<div class="math-block">$S$</div>' in page
    assert 'name="label" value="B"' in admin.get(f"/admin/contests/{cid}/problems/new").text

    # 問題文の欄しか無い問題には見出しを付けない
    old = new_problem(admin, cid, "Z", "見出しなし", statement="本文だけ")
    page = admin.get(f"/problems/{old}").text
    assert "本文だけ" in page and "<h2>問題文</h2>" not in page
    assert "テストケースがまだありません" in admin.post(
        f"/admin/contests/{cid}/problems/new", data={"label": "Y", "title": "空"}).text


def test_save_is_all_or_nothing(admin):
    cid = new_contest(admin, "保存エラーのコンテスト")
    pid = new_problem(admin, cid, "A", "元の題名")
    url = f"/admin/problems/{pid}"
    for data, files, message in [
        ({"title": " "}, None, "必須"),
        ({"points": "abc"}, None, "点数の値が不正"),
        ({"judge_mode": "special"}, None, "判定プログラムを入力してください"),
        (case(1, "sample1", "1", "", kind="sample"), None, "出力が空のサンプルがあります（sample1.txt）"),
        ({}, [("images", ("big.png", PNG_1PX + b"x" * 2 * 1024 * 1024, "image/png"))], "2MB"),
    ]:
        r = admin.post(url, headers=JSON, data={"title": "新しい題名", "statement": "x", **data}, files=files)
        assert r.status_code == 400 and message in r.json()["messages"][0][1], message
    with SessionLocal() as db:
        assert (db.get(Problem, pid).title, db.get(Problem, pid).statement) == ("元の題名", "")
        # 作成に失敗したときも、問題は残らない
        r = admin.post(f"/admin/contests/{cid}/problems/new", headers=JSON, data={
            "label": "B", "title": "失敗", **case(1, "sample1", "1", "", kind="sample")})
        assert r.status_code == 400
        assert db.scalars(select(Problem.title).where(Problem.contest_id == cid)).all() == ["元の題名"]
    # ログインしていなければ保存もプレビューもできない
    for path in (url, "/admin/preview"):
        r = TestClient(app).post(path, headers=JSON, data={"title": "x"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin/login"


def test_edit_changes_only_sent_fields(admin):
    """送った欄だけが変わる（複数人が同じ問題の別の欄を直しても、互いに上書きしない）。"""
    cid = new_contest(admin, "編集のコンテスト")
    pid = new_problem(admin, cid, "A", "題名", statement="本文", constraints="制約", points="300",
                      **case(1, "sample1", "1", "2", kind="sample", note="説明"),
                      **case(2, "sample2", "3", "4", kind="sample"))
    url = f"/admin/problems/{pid}"
    ids = {name: c.id for name, c in cases_of(pid).items()}

    admin.post(url, data={"constraints": "", "output_format": "出力"})  # 空にした欄は消える
    with SessionLocal() as db:
        p = db.get(Problem, pid)
        assert (p.title, p.statement, p.constraints, p.output_format, p.points) == ("題名", "本文", "", "出力", 300)

    # サンプルも変えた欄だけが変わる
    admin.post(url, data={f"sample-{ids['sample1']}-output": "20"})
    c = cases_of(pid)["sample1"]
    assert (c.input_data, c.output_data, c.note) == (b"1\n", b"20\n", "説明")

    # 削除と同時に、同じ名前のケースを登録し直せる
    r = admin.post(url, headers=JSON, data={
        "delete_case": [ids["sample1"]], **case(1, "sample1", "9", "9", kind="sample"),
        **case(2, "sample3", "5", "6", kind="sample"), **case(3, "10", "0", "0"),
    })
    assert r.status_code == 200, r.text
    cases = cases_of(pid)
    assert {n: c.output_data for n, c in cases.items()} == {
        "sample1": b"9\n", "sample2": b"4\n", "sample3": b"6\n", "10": b"0\n"}
    assert cases["sample1"].note == ""
    # サンプルにする・外す
    admin.post(url, data={"make_sample": cases["10"].id, "unmake_sample": cases["sample2"].id})
    assert {n for n, c in cases_of(pid).items() if c.is_sample} == {"10", "sample1", "sample3"}

    # 1000 件を超えるケースもまとめて削除できる（フォームの項目数の上限は、既定では 1000）
    r = admin.post(url, headers=JSON, data={"delete_case": list(range(10**6, 10**6 + 1500))}, files={"images": ("", b"")})
    assert r.status_code == 200, r.text

    # 他の問題のケースは、id を指定しても変えられない
    other = new_problem(admin, cid, "B", "別の問題")
    admin.post(f"/admin/problems/{other}", data={"delete_case": cases["10"].id, "unmake_sample": cases["10"].id})
    assert cases_of(pid)["10"].is_sample


def test_preview_does_not_save(admin):
    cid = new_contest(admin, "プレビューのコンテスト")
    r = admin.post("/admin/preview", data={
        "label": "A", "title": "下書き", "statement": ":::details 部分列とは\n説明\n:::", "constraints": "- $N$",
        **case(1, "sample1", "1", "2", kind="sample", note=""),
    })
    assert "<summary>部分列とは</summary>" in r.text and "<h2>制約</h2>" in r.text and "入力例 1" in r.text
    assert "<html" not in r.text  # 差し込む部分だけを返す

    pid = new_problem(admin, cid, "A", "保存済み", statement="元の本文",
                      **case(1, "sample1", "1", "111", kind="sample"), **case(2, "sample2", "", "222", kind="sample"),
                      **case(3, "x", "x", "333"), **case(4, "sample_big", "7\n" * 3000, "444", kind="sample"))
    before = cases_of(pid)
    r = admin.post(f"/admin/preview?problem_id={pid}", data={
        "title": "保存済み", "statement": "直した本文", f"sample-{before['sample1'].id}-output": "999",
        "delete_case": before["sample2"].id, "make_sample": before["x"].id,
    })
    assert "直した本文" in r.text and "999" in r.text and "333" in r.text and "444" in r.text
    assert "111" not in r.text and "222" not in r.text and "全 3000 行" in r.text
    # 保存した後と同じく、テスト名の順に並べる
    r = admin.post(f"/admin/preview?problem_id={pid}", data={
        f"sample-{before['sample1'].id}-name": "sample10", **case(1, "sample9", "", "555", kind="sample")})
    assert r.text.index("222") < r.text.index("555") < r.text.index("111") < r.text.index("444")
    with SessionLocal() as db:
        assert db.get(Problem, pid).statement == "元の本文"
    after = cases_of(pid)
    assert after.keys() == before.keys() and after["sample1"].output_data == b"111\n" and not after["x"].is_sample


def test_old_statement_is_split_into_fields(admin):
    """見出しを付けて 1 つの欄に書かれた以前の問題文は、編集画面で欄ごとに分けて表示する。"""
    cid = new_contest(admin, "以前の問題文")
    text = "## 問題文\n\n本文\n\n## 制約\n\n- 制約 1\n\n## 入力\n\n入力の形式\n\n## 出力\n\n答え"
    pid = new_problem(admin, cid, "A", "以前の問題", statement=text)
    page = admin.get(f"/admin/problems/{pid}").text
    assert "欄ごとに分けました" in page and "data-send-all" in page
    assert ">\n- 制約 1</textarea>" in page.replace("\r\n", "\n")
    with SessionLocal() as db:
        assert db.get(Problem, pid).statement == text  # 表示しただけでは変わらない
    assert admin.get(f"/problems/{pid}").text.count("<h2>制約</h2>") == 1


def test_special_judge_checks_samples_on_save(admin, monkeypatch):
    """特別ジャッジの問題を保存すると、サンプルの出力が判定プログラムで正解になるかを確かめる。"""
    checked = []

    def rejected_samples(source, samples):  # ジャッジは呼ばず、出力が 5 5 以外なら不正解とする
        checked.append([name for name, _, _ in samples])
        return [(name, "sum is 11") for name, _, output in samples if output != b"5 5\n"]

    monkeypatch.setattr("app.routes.admin.rejected_samples", rejected_samples)
    cid = new_contest(admin, "特別ジャッジの確認", visible=False)
    r = admin.post(f"/admin/contests/{cid}/problems/new", headers=JSON, data={
        "label": "A", "title": "和", "judge_mode": "special", "checker_source": "int main(){}",
        **case(1, "sample1", "10", "5 5", kind="sample"), **case(2, "sample2", "10", "5 6", kind="sample"),
        **case(3, "01", "1", "0 1"),
    })
    assert checked == [["sample1.txt", "sample2.txt"]]  # サンプル以外のケースは調べない
    warnings = [m for c, m in r.json()["messages"] if c == "warn"]
    assert len(warnings) == 1 and "sample2" in warnings[0] and "sum is 11" in warnings[0]

    # 直すと警告が消える。判定方法を変えたら調べない
    url = r.json()["url"]
    case_id = cases_of(int(url.rsplit("/", 1)[1]))["sample2"].id
    r = admin.post(url, headers=JSON, data={f"sample-{case_id}-output": "5 5"})
    assert {c for c, _ in r.json()["messages"]} == {"success"}
    assert "サンプル 2 件の出力は、判定プログラムですべて正解になりました。" in r.json()["messages"][-1][1]
    # 判定プログラムの確認は AC チェックに含まれるので、同時に頼んだときは保存では調べない
    admin.post(url, headers=JSON, data={"check": "1", "solution_source": "int main(){}"})
    admin.post(url, headers=JSON, data={"judge_mode": "exact"})
    assert len(checked) == 2


def test_special_judge_outputs_are_optional(admin, monkeypatch):
    """特別ジャッジでは、サンプル以外の出力を省略できる。すでにある出力は残る（判定プログラムが読める）。"""
    monkeypatch.setattr("app.routes.admin.rejected_samples", lambda source, samples: [])
    cid = new_contest(admin, "特別ジャッジの出力", visible=False)
    pid = new_problem(admin, cid, "A", **case(1, "sample1", "1", "1", kind="sample"), **case(2, "a", "2", "20"))
    url = f"/admin/problems/{pid}"

    def save(**data):
        r = admin.post(url, headers=JSON, data=data)
        return r.status_code, [m for category, m in r.json()["messages"] if category != "success"]

    assert save(judge_mode="special", checker_source="int main(){}", **case(1, "b", "3")) == (200, [])
    assert {n: c.output_data for n, c in cases_of(pid).items()} == {"sample1": b"1\n", "a": b"20\n", "b": b""}
    # サンプルには出力が要る
    b = cases_of(pid)["b"].id
    status, messages = save(make_sample=b)
    assert status == 400 and "出力が空のサンプルがあります（b.txt）" in messages[0]
    # ほかの判定方法に戻すと、出力の無いテストケースを知らせる
    status, messages = save(judge_mode="exact")
    assert status == 200 and "出力が空のテストケースがあります（b.txt）" in messages[0]
    assert save(**{f"case-{b}-output": "30"}) == (200, [])
    assert cases_of(pid)["a"].output_data == b"20\n"


def test_preview_is_same_as_problem_page(admin):
    """プレビューは、題名・制限・配点も含めて実際の問題ページと同じ表示になる。"""
    cid = new_contest(admin, "見た目のコンテスト")
    fields = {
        "label": "A", "title": "見た目", "points": "300", "time_limit_ms": "2500", "memory_limit_mb": "512",
        "judge_mode": "float", "float_tolerance": "1e-6", "statement": "$N$ と ![図](fig.png =300x)", "constraints": "- $N$",
    }
    sample = {"name": "sample1", "input": "1", "output": "2", "note": "**説明**"}
    pid = new_problem(admin, cid, **fields, **{f"sample-new1-{k}": v for k, v in sample.items()})
    case_id = cases_of(pid)["sample1"].id
    preview = admin.post(f"/admin/preview?problem_id={pid}", data={
        **fields, **{f"sample-{case_id}-{k}": v for k, v in sample.items()}}).text.strip()
    page = admin.get(f"/problems/{pid}").text
    assert preview in page and page.count("<h1") == 1
    for text in (
        "<h1>A - 見た目</h1>", "配点: 300 点", "相対誤差が 1e-06 以下なら正解", 'width="300"',
        "実行時間制限: <strong>2.5 sec</strong> / メモリ制限: 512 MiB",  # いつもと違う実行時間制限だけ太字
    ):
        assert text in preview, text
    page = admin.get(f"/contests/{cid}/problems").text
    assert "<strong>2.5 sec</strong>" in page and ">512 MiB</td>" in page

    # いつもの実行時間制限は太字にしない。書きかけで数として読めない欄は、初期値で表示する
    assert 'name="memory_limit_mb" value="256"' in admin.get(f"/admin/contests/{cid}/problems/new").text
    preview = admin.post("/admin/preview", data={"label": "B", "title": "x", "points": "", "memory_limit_mb": "-"}).text
    assert "実行時間制限: 2 sec / メモリ制限: 256 MiB" in preview and "配点: 100 点" in preview


def check_status(pid) -> str:
    with SessionLocal() as db:
        return db.get(Problem, pid).solution_status


def set_check(pid, status, **result):
    """AC チェックが終わった状態にする。"""
    with SessionLocal() as db:
        problem = db.get(Problem, pid)
        problem.solution_status, problem.solution_result = status, result
        db.commit()


def test_solution_check(admin):
    """模範解答の AC チェックを保存と同時に始められ、判定に関わるものを変えると外れる。"""
    cid = new_contest(admin, "ACチェックのコンテスト")
    new_url = f"/admin/contests/{cid}/problems/new"
    sample = case(1, "sample1", "1", "2", kind="sample", note="説明")
    solution = {"solution_language": "cpp", "solution_source": "int main(){} // SECRET"}
    base = {"label": "A", "title": "模範解答", "check": "1"}
    for extra, message in [
        ({**sample}, "模範解答を入力してください"),
        ({**solution}, "サンプルかテストケースを登録してください"),
        ({**sample, **solution, "solution_language": "cobol"}, "このサーバーでは使えません"),
        ({**sample, **solution, "solution_source": "x" * 70000}, "模範解答が大きすぎます"),
    ]:
        r = admin.post(new_url, headers=JSON, data={**base, **extra})
        assert r.status_code == 400 and message in r.json()["messages"][0][1], message
    r = admin.post(new_url, headers=JSON, data={**base, **sample, **solution})
    url = r.json()["url"]
    pid = int(url.rsplit("/", 1)[1])
    assert check_status(pid) == WJ
    for path in (url, f"{url}/check"):
        assert "ACチェック中" in admin.get(path).text and "data-pending" in admin.get(path).text

    # 結果の表示。模範解答は参加者には見えない
    set_check(pid, WA, total=2, time_ms=3, memory_kb=4, message="", failed={
        "name": "sample1.txt", "number": 1, "input": "1\n", "output": "<b>", "expected": "2\n"})
    text = admin.get(f"{url}/check").text
    assert "ACチェック失敗（WA）" in text and "2 件中 1 件目の「sample1.txt」" in text and "&lt;b&gt;" in text
    set_check(pid, WA, rejected_samples=[["sample1.txt", "sum is 11"]])  # 特別ジャッジで、出力例が不正解になった
    text = admin.get(f"{url}/check").text
    assert "サンプルの出力例が、判定プログラムで不正解になりました" in text and "<code>sample1.txt</code>: sum is 11" in text
    set_check(pid, AC, total=2, time_ms=3, memory_kb=4, message="")
    assert "2 件すべて正解しました" in admin.get(f"{url}/check").text
    for path in (url, f"/admin/contests/{cid}"):
        assert "ACチェック済み" in admin.get(path).text
    judy = user_client("judy@example.com", "Judy")
    assert "SECRET" in admin.get(url).text and "SECRET" not in judy.get(f"/problems/{pid}").text
    assert judy.get(f"{url}/check", follow_redirects=False).headers["location"] == "/admin/login"

    # 判定に関わらない変更や、同じ値の保存では外れない
    case_id = cases_of(pid)["sample1"].id
    admin.post(url, data={"title": "別の題名", "statement": "本文", "points": "200", "time_limit_ms": "2000",
                          **solution, f"sample-{case_id}-note": "別の説明", f"sample-{case_id}-name": "別の名前"})
    assert check_status(pid) == AC
    # 判定に関わる変更をすると外れて、そのことを知らせる
    for data in [
        {f"sample-{case_id}-output": "3"}, case(1, "sample2", "", "5", kind="sample"), case(1, "01", "1", "2"),
        {"unmake_sample": case_id}, {"make_sample": case_id}, {"delete_case": case_id},
        {"time_limit_ms": "1000"}, {"memory_limit_mb": "512"}, {"judge_mode": "float"},
        {"solution_source": "int main(){}"}, {"solution_language": "c"},
    ]:
        set_check(pid, AC)
        r = admin.post(url, headers=JSON, data=data)
        assert any("「ACチェック済み」を外しました" in m for _, m in r.json()["messages"]), data
        assert check_status(pid) == "", data
    # チェック中に変えたときは、終わるのを待たずに外す。もう一度頼むとやり直す
    set_check(pid, JUDGING)
    admin.post(url, data={"time_limit_ms": "3000"})
    assert check_status(pid) == ""
    admin.post(url, data={"check": "1"})
    assert check_status(pid) == WJ


def test_publish_requires_ac_check(admin):
    """すべての問題が AC チェック済みでないと公開できない。その状況を、管理者にはコンテスト一覧にも表示する。"""
    cid = new_contest(admin, "公開前のコンテスト", visible=False)

    def visible() -> bool:
        with SessionLocal() as db:
            return db.get(Contest, cid).visible

    def save(**data):
        return admin.post(f"/admin/contests/{cid}", data={"name": "公開前のコンテスト", **data}).text

    def publish(**data):
        return save(visible="1", **data)

    def badge(client, path="/contests") -> str:
        """一覧の、このコンテストの行。"""
        return client.get(path).text.split("公開前のコンテスト", 1)[1].split("</tr>", 1)[0]

    # 問題が無ければ公開できない。ほかの設定は保存する
    assert "問題 0 問" in badge(admin) and f'href="/admin/contests/{cid}">編集</a>' in badge(admin)
    page = publish(penalty_minutes="7")
    assert "公開できませんでした。問題が 1 問もありません。" in page and "まだ公開できません。" in page and not visible()
    assert "設定を保存しました" in page and "公開しました" not in page
    with SessionLocal() as db:
        assert db.get(Contest, cid).penalty_minutes == 7

    # 済んでいない問題が 1 つでもあれば公開できない
    a, b = new_problem(admin, cid, "A"), new_problem(admin, cid, "B")
    set_check(a, AC)
    set_check(b, WA)
    assert "ACチェック 1 / 2 問" in badge(admin) and "ACチェック 1 / 2 問" in badge(admin, "/admin")
    assert "ACチェックが済んでいない問題があります（B）。" in publish() and not visible()
    set_check(b, AC)
    assert "全 2 問 ACチェック済み" in badge(admin)
    page = save()  # 設定を保存しただけでは公開されない
    assert not visible() and ">公開する</button>" in page and ">非公開にする</button>" not in page
    page = publish()
    assert "コンテストを公開しました" in page and "公開できません" not in page and visible()
    assert ">公開する</button>" not in page and ">非公開にする</button>" in page  # 公開中は、ボタンが入れ替わる
    save()
    assert visible()

    # 公開した後は、ケースを直して AC チェックが外れても公開したままにし、作問者に知らせる
    r = admin.post(f"/admin/problems/{b}", headers=JSON, data=case(1, "01", "1", "2"))
    assert any("済んでいないまま公開中" in m for _, m in r.json()["messages"])
    assert "公開中ですが、ACチェックが済んでいない問題があります（B）。" in save() and visible()
    # 状況と編集ボタンは、参加者には見えない
    kate = user_client("kate@example.com", "Kate")
    assert "ACチェック" not in badge(kate) and "編集" not in badge(kate)

    # 非公開にするのはいつでもできるが、公開し直すにはまた全問の AC チェックが要る
    page = save(visible="0", penalty_minutes="9")
    assert "コンテストを非公開にしました" in page and ">公開する</button>" in page and not visible()
    assert kate.get(f"/contests/{cid}").status_code == 404
    with SessionLocal() as db:
        assert db.get(Contest, cid).penalty_minutes == 9
    assert "公開できませんでした。ACチェックが済んでいない問題があります（B）。" in publish() and not visible()


def test_case_names(admin):
    cid = new_contest(admin, "テスト名のコンテスト")
    pid = new_problem(admin, cid, "A", **case(1, "a.txt", "1", "1"), **case(2, " b ", "2", "2"), **case(3, "sample1", "3", "3", kind="sample"))
    url = f"/admin/problems/{pid}"
    cases = cases_of(pid)
    assert cases.keys() == {"a", "b", "sample1"}  # 「.txt」は画面で付けるので、書かれていたら除く
    a, b = cases["a"].id, cases["b"].id

    for data, message in [
        ({f"case-{a}-name": " .txt"}, "テスト名が空"), (case(1, "", "1", "1"), "テスト名が空"),
        ({f"case-{a}-name": "b"}, "テスト名が重複しています（b.txt）"), (case(1, "sample1", "1", "1"), "重複しています（sample1.txt）"),
        ({**case(1, "c", "1", "1"), **case(2, "c.txt", "1", "1")}, "重複しています（c.txt）"),
        (case(1, "x" * 101, "1", "1"), "100 文字まで"),
    ]:
        r = admin.post(url, headers=JSON, data=data)
        assert r.status_code == 400 and message in r.json()["messages"][0][1], message
    # 入れ替えや、空いた名前への変更ができる
    admin.post(url, data={f"case-{a}-name": "b", f"case-{b}-name": "a"})
    assert {n: c.input_data for n, c in cases_of(pid).items()} == {"a": b"2\n", "b": b"1\n", "sample1": b"3\n"}
    admin.post(url, data={f"case-{a}-name": "a", "delete_case": b})
    assert {n: c.id for n, c in cases_of(pid).items() if n != "sample1"} == {"a": a}
    # どんな名前でも並べられる
    admin.post(url, data={**case(1, "a10", "1", "1"), **case(2, "a9", "1", "1"), **case(3, "①", "1", "1"), **case(4, "<b>/\"２", "1", "1")})
    page = admin.get(url).text
    names = ["&lt;b&gt;/&#34;２", "a", "a9", "a10", "①"]
    assert [page.index(f'value="{name}"') for name in names] == sorted(page.index(f'value="{name}"') for name in names)


def test_case_contents_from_text_or_file(admin):
    """入力と出力は、書いてもファイルを選んでも同じ中身になる。"""
    cid = new_contest(admin, "ケースの中身のコンテスト")
    pid = new_problem(admin, cid, "A")
    url = f"/admin/problems/{pid}"
    r = admin.post(url, data=case(1, "text", "1 2\r\n3", "4") | {"case-new2-name": "file"}, files=[
        ("case-new2-input", ("in/x.txt", b"1 2\r\n3")), ("case-new2-output", ("x.out", b"4\n")),
    ])
    assert "テストケースを 2 件追加しました" in r.text
    cases = cases_of(pid)
    for name in ("text", "file"):
        assert (cases[name].input_data, cases[name].output_data) == (b"1 2\n3\n", b"4\n"), name

    # 選んでいないファイル欄は、ブラウザが名前の無いファイルとして送る。書いた内容を消さないように無視する
    part = '--x\r\nContent-Disposition: form-data; name="sample-new1-output"'
    body = f'{part}\r\n\r\n98765\r\n{part}; filename=""\r\nContent-Type: application/octet-stream\r\n\r\n\r\n--x--\r\n'
    r = admin.post("/admin/preview", content=body, headers={"Content-Type": "multipart/form-data; boundary=x"})
    assert "98765" in r.text

    # 片方だけを差し替えられる。空のファイルは「出力なし」ではなく、何も出力しないのが正解という意味になる
    case_id = cases["file"].id
    admin.post(url, files=[(f"case-{case_id}-output", ("x.out", b""))])
    c = cases_of(pid)["file"]
    assert (c.input_data, c.output_data) == (b"1 2\n3\n", b"\n")

    # 1 MB を超える入力も貼り付けられる
    big = "123456789 " * 150_000
    assert admin.post(url, headers=JSON, data=case(1, "big", big, "1")).status_code == 200
    admin.post(url, files=[("case-new1-input", ("bin", b"\xff\x00")), ("case-new1-output", ("o", b"1"))], data={"case-new1-name": "bin"})
    cases = cases_of(pid)
    assert len(cases["big"].input_data) == len(big) + 1

    # 登録済みの中身は、作問画面でカードを開いたときに読み込む
    page = admin.get(url).text
    assert f'data-case="{case_id}" data-input-size="6" data-output-size="1"' in page and "1 2\n3" not in page
    text = admin.get(f"{url}/testcases/{case_id}").text
    assert f'<textarea name="case-{case_id}-input"' in text and ">\n1 2\n3\n</textarea>" in text
    for name in ("big", "bin"):  # 大きいものや、文字として読めないものは、ファイルでだけ差し替えられる
        text = admin.get(f"{url}/testcases/{cases[name].id}").text
        assert f'<textarea name="case-{cases[name].id}-input"' not in text and "先頭だけ表示しています" in text and len(text) < 5000
    other = new_problem(admin, cid, "B")
    assert admin.get(f"/admin/problems/{other}/testcases/{case_id}").status_code == 404
    r = TestClient(app).get(f"{url}/testcases/{case_id}", follow_redirects=False)
    assert r.headers["location"] == "/admin/login"


def test_copy_problem(admin):
    """JSON の中身を作成画面から送ると（problem_form.js の fillProblem と同じ）、同じ問題ができる。"""
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256))
    source, target = new_contest(admin, "コピー元", visible=False), new_contest(admin, "コピー先", visible=False)
    data = {
        "label": "C", "title": "コピーする問題", "points": "350", "time_limit_ms": "3000", "memory_limit_mb": "512",
        "statement": '"引用" と $\\sum$\n\n![図](図_1.png =400x)', "constraints": "- $1 \\leq N$",
        "input_format": "```\n$N$\n```", "output_format": "答え", "judge_mode": "float", "float_tolerance": "1e-9",
        "checker_source": "int main() {}", "solution_language": "cpp", "solution_source": "int main() { return 0; }",
        **case(1, "sample1", "1\n", "0.5\n", kind="sample", note="$1$ の半分"), **case(2, "handmade_10", "", "3\n"),
        **case(3, "handmade_2", "2\n"),
    }
    files = [("images", ("図_1.png", png, "image/png")), ("case-new4-input", ("x", b"\xff\xfe\n")), ("case-new4-output", ("y", b"1\n"))]
    r = admin.post(f"/admin/contests/{source}/problems/new", data={**data, "case-new4-name": "binary"}, files=files)
    pid = int(str(r.url).rsplit("/", 1)[1])

    r = admin.get(f"/admin/problems/{pid}/problem.json")
    copied = r.json()
    assert r.text.startswith('{\n "format": "rippro-judge-problem"') and "label" not in copied
    assert (copied["title"], copied["points"], copied["float_tolerance"]) == ("コピーする問題", 350, 1e-9)
    assert copied["statement"] == data["statement"] and copied["solution_source"] == data["solution_source"]
    assert [(c["name"], c["is_sample"], c["input"], c["output"], c["note"]) for c in copied["testcases"]] == [
        ("binary", False, {"base64": "//4K"}, "1\n", ""), ("handmade_2", False, "2\n", "", ""),
        ("handmade_10", False, "", "3\n", ""), ("sample1", True, "1\n", "0.5\n", "$1$ の半分"),
    ]

    images, testcases = copied.pop("images"), copied.pop("testcases")
    data = {"label": "A", **{key: str(value) for key, value in copied.items() if key != "format"}}
    files = [("images", (i["name"], b64decode(i["base64"]), i["type"])) for i in images]
    for n, c in enumerate(testcases):
        prefix = f"{'sample' if c['is_sample'] else 'case'}-new{n}"
        data |= {f"{prefix}-name": c["name"], f"{prefix}-note": c["note"]}
        for kind in ("input", "output"):
            if isinstance(c[kind], str):
                data[f"{prefix}-{kind}"] = c[kind]
            else:
                files.append((f"{prefix}-{kind}", ("x", b64decode(c[kind]["base64"]))))
    r = admin.post(f"/admin/contests/{target}/problems/new", data=data, files=files)
    new_pid = int(str(r.url).rsplit("/", 1)[1])
    assert new_pid != pid
    assert admin.get(f"/admin/problems/{new_pid}/problem.json").text == admin.get(f"/admin/problems/{pid}/problem.json").text


def test_copy_old_statement_by_field(admin):
    """1 つの欄に書かれた以前の問題文は、編集画面と同じように、欄ごとに分けてコピーする。"""
    cid = new_contest(admin, "以前の問題文のコピー")
    pid = new_problem(admin, cid, "A", statement="和を求めよ。\n\n## 制約\n\n- $N \\leq 5$\n\n## 入力\n\n$N$")
    copied = admin.get(f"/admin/problems/{pid}/problem.json").json()
    assert copied["statement"] == "和を求めよ。" and copied["constraints"] == "- $N \\leq 5$" and copied["input_format"] == "$N$"


def test_download_testcases(admin):
    cid = new_contest(admin, "テストケースのダウンロード")
    pid = new_problem(
        admin, cid, "A", **case(1, "sample1", "1\n", "2\n", kind="sample"), **case(2, "手作り 1", "3\n", "4\n"),
        **case(3, "../a:b", "5\n"),
    )
    empty = new_problem(admin, cid, "B")
    r = admin.get(f"/admin/problems/{pid}/testcases.zip")
    assert r.headers["content-type"] == "application/zip"
    with ZipFile(io.BytesIO(r.content)) as archive:
        assert archive.testzip() is None
        assert {name: archive.read(name).decode() for name in archive.namelist()} == {
            "in/sample1.txt": "1\n", "out/sample1.txt": "2\n", "in/手作り 1.txt": "3\n", "out/手作り 1.txt": "4\n",
            "in/.._a_b.txt": "5\n",  # 出力は登録していない
        }
    assert ZipFile(io.BytesIO(admin.get(f"/admin/problems/{empty}/testcases.zip").content)).namelist() == []

    cases = cases_of(pid)
    url = f"/admin/problems/{pid}/testcases/{cases['手作り 1'].id}"
    assert admin.get(f"{url}/input.txt").text == "3\n" and admin.get(f"{url}/output.txt").text == "4\n"
    assert f'href="{url}/input.txt"' in admin.get(url).text  # カードを開いたときに読み込む欄
    assert admin.get(f"{url}/note.txt").status_code == 404
    assert admin.get(url.replace(f"/{pid}/", f"/{empty}/") + "/input.txt").status_code == 404

    anyone = TestClient(app)
    for path in ("problem.json", "testcases.zip", f"testcases/{cases['手作り 1'].id}/input.txt"):
        assert "管理者ログイン" in anyone.get(f"/admin/problems/{pid}/{path}").text

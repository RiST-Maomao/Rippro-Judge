"""画面の一連の流れのテスト（ジャッジ自体は呼ばず、結果を直接書き込む）。"""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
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
    r = admin.post(f"/admin/problems/{pid}", files=[
        ("testcases", ("input1.txt", b"1 2\n")), ("testcases", ("output1.txt", b"3\n")),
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
    r = admin.post(f"/admin/problems/{pid}", data={"sample-new1-input": "1 2", "sample-new1-output": "3"})
    assert "問題を保存しました" in r.text and "sample1" in r.text
    admin.post(f"/admin/problems/{pid}", files=[
        ("testcases", ("sample_2.in", b"5 5\n")), ("testcases", ("sample_2.out", b"10\n")),
        ("testcases", ("big.in", b"7 8\n")), ("testcases", ("big.out", b"15\n")),
    ])
    # 画像のアップロード（画像でないファイルが混ざっていたら何も保存しない）
    svg = ("images", ("evil.svg", b"<svg onload=alert(1)>", "image/svg+xml"))
    r = admin.post(f"/admin/problems/{pid}", files=[("images", ("fig.png", PNG_1PX, "image/png")), svg])
    assert "evil.svg" in r.text and admin.get(f"/problems/{pid}/assets/fig.png").status_code == 404
    r = admin.post(f"/admin/problems/{pid}", files=[("images", ("fig.png", PNG_1PX, "image/png"))])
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
    admin.post(f"/admin/problems/{p.id}", files=[
        ("testcases", ("sample_big.in", big_in.encode())), ("testcases", ("sample_big.out", b"42\n")),
        ("testcases", ("secret.in", b"1\n")), ("testcases", ("secret.out", b"2\n")),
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


JSON = {"Accept": "application/json"}  # 作問画面の JavaScript からの保存


def cases_of(pid) -> dict[str, Testcase]:
    with SessionLocal() as db:
        return {c.name: c for c in db.scalars(select(Testcase).where(Testcase.problem_id == pid))}


def test_create_problem_in_one_go(admin):
    """作成画面だけで、本文の各項目・画像・サンプル・テストケースをまとめて登録できる。"""
    cid = new_contest(admin, "一度に作るコンテスト")
    page = admin.get(f"/admin/contests/{cid}/problems/new").text
    assert 'name="label" value="A"' in page  # 問題記号の候補
    for name in ("constraints", "input_format", "output_format", "images", "testcases", "sample-new__N__-input"):
        assert f'name="{name}"' in page, name

    r = admin.post(f"/admin/contests/{cid}/problems/new", headers=JSON, data={
        "label": "A", "title": "部分列", "statement": "文字列 $S$ がある。\n\n![図](fig.png)",
        "constraints": "- $1 \\leq |S|$", "input_format": "```\n$S$\n```", "output_format": "答えを出力せよ。",
        "sample-new1-input": "abc", "sample-new1-output": "7", "sample-new1-note": "**7** 通りあります。",
        "sample-new2-input": "", "sample-new2-output": "", "sample-new2-note": "",  # 空の欄は無視する
        "sample-new3-input": "", "sample-new3-output": "0", "sample-new3-note": "",  # 入力の無いサンプル
    }, files=[
        ("images", ("fig.png", PNG_1PX, "image/png")),
        ("testcases", ("in/01.txt", b"aa\n")), ("testcases", ("01.out", b"2\n")), ("testcases", ("memo.md", b"x")),
    ])
    assert r.status_code == 200, r.text
    messages = [m for _, m in r.json()["messages"]]
    assert messages[0] == "問題 A を作成しました。" and any("memo.md" in m for m in messages)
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
        ({"sample-new1-input": "1", "sample-new1-output": " "}, None, "出力が空のサンプル"),
        ({}, [("testcases", ("broken.zip", b"not a zip"))], "読み込めませんでした"),
        ({}, [("images", ("big.png", PNG_1PX + b"x" * 2 * 1024 * 1024, "image/png"))], "2MB"),
    ]:
        r = admin.post(url, headers=JSON, data={"title": "新しい題名", "statement": "x", **data}, files=files)
        assert r.status_code == 400 and message in r.json()["messages"][0][1], message
    with SessionLocal() as db:
        assert (db.get(Problem, pid).title, db.get(Problem, pid).statement) == ("元の題名", "")
        # 作成に失敗したときも、問題は残らない
        r = admin.post(f"/admin/contests/{cid}/problems/new", headers=JSON, data={
            "label": "B", "title": "失敗", "sample-new1-input": "1", "sample-new1-output": ""})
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
                      **{"sample-new1-input": "1", "sample-new1-output": "2", "sample-new1-note": "説明",
                         "sample-new2-input": "3", "sample-new2-output": "4"})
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

    # 削除と同時に同じ名前のケースを登録し直せる。追加したサンプルの番号は今あるものの続き
    r = admin.post(url, headers=JSON, data={
        "delete_case": [ids["sample1"]], "sample-new1-input": "5", "sample-new1-output": "6",
    }, files=[("testcases", ("sample1.in", b"9\n")), ("testcases", ("sample1.out", b"9\n")),
              ("testcases", ("10.in", b"0\n")), ("testcases", ("10.out", b"0\n"))])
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
        "sample-new1-input": "1", "sample-new1-output": "2", "sample-new1-note": "",
    })
    assert "<summary>部分列とは</summary>" in r.text and "<h2>制約</h2>" in r.text and "入力例 1" in r.text
    assert "<html" not in r.text  # 差し込む部分だけを返す

    pid = new_problem(admin, cid, "A", "保存済み", statement="元の本文",
                      **{"sample-new1-input": "1", "sample-new1-output": "111", "sample-new2-output": "222"})
    admin.post(f"/admin/problems/{pid}", files=[
        ("testcases", ("x.in", b"x\n")), ("testcases", ("x.out", b"333\n")),
        ("testcases", ("sample_big.in", b"7\n" * 3000)), ("testcases", ("sample_big.out", b"444\n"))])
    before = cases_of(pid)
    r = admin.post(f"/admin/preview?problem_id={pid}", data={
        "title": "保存済み", "statement": "直した本文", f"sample-{before['sample1'].id}-output": "999",
        "delete_case": before["sample2"].id, "make_sample": before["x"].id,
    })
    assert "直した本文" in r.text and "999" in r.text and "333" in r.text and "444" in r.text
    assert "111" not in r.text and "222" not in r.text and "全 3000 行" in r.text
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
    cid = new_contest(admin, "特別ジャッジの確認")
    r = admin.post(f"/admin/contests/{cid}/problems/new", headers=JSON, data={
        "label": "A", "title": "和", "judge_mode": "special", "checker_source": "int main(){}",
        "sample-new1-input": "10", "sample-new1-output": "5 5", "sample-new2-input": "10", "sample-new2-output": "5 6",
    }, files=[("testcases", ("01.in", b"1\n")), ("testcases", ("01.out", b"0 1\n"))])
    assert checked == [["sample1", "sample2"]]  # サンプル以外のケースは調べない
    warnings = [m for c, m in r.json()["messages"] if c == "warn"]
    assert len(warnings) == 1 and "sample2" in warnings[0] and "sum is 11" in warnings[0]

    # 直すと警告が消える。判定方法を変えたら調べない
    url = r.json()["url"]
    case_id = cases_of(int(url.rsplit("/", 1)[1]))["sample2"].id
    r = admin.post(url, headers=JSON, data={f"sample-{case_id}-output": "5 5"})
    assert {c for c, _ in r.json()["messages"]} == {"success"}
    assert "サンプル 2 件の出力は、判定プログラムですべて正解になりました。" in r.json()["messages"][-1][1]
    admin.post(url, headers=JSON, data={"judge_mode": "exact"})
    assert len(checked) == 2


def test_preview_is_same_as_problem_page(admin):
    """プレビューは、題名・制限・配点も含めて実際の問題ページと同じ表示になる。"""
    cid = new_contest(admin, "見た目のコンテスト")
    fields = {
        "label": "A", "title": "見た目", "points": "300", "time_limit_ms": "2500", "memory_limit_mb": "512",
        "judge_mode": "float", "float_tolerance": "1e-6", "statement": "$N$ と ![図](fig.png =300x)", "constraints": "- $N$",
    }
    sample = {"input": "1", "output": "2", "note": "**説明**"}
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
    sample = {"sample-new1-input": "1", "sample-new1-output": "2", "sample-new1-note": "説明"}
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
        "name": "sample1", "number": 1, "input": "1\n", "output": "<b>", "expected": "2\n"})
    text = admin.get(f"{url}/check").text
    assert "ACチェック失敗（WA）" in text and "2 件中 1 件目の「sample1」" in text and "&lt;b&gt;" in text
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
                          **solution, f"sample-{case_id}-note": "別の説明"})
    assert check_status(pid) == AC
    # 判定に関わる変更をすると外れて、そのことを知らせる
    upload = [("testcases", ("01.in", b"1\n")), ("testcases", ("01.out", b"2\n"))]
    for data, files in [
        ({f"sample-{case_id}-output": "3"}, None), ({"sample-new1-output": "5"}, None), ({}, upload),
        ({"unmake_sample": case_id}, None), ({"make_sample": case_id}, None), ({"delete_case": case_id}, None),
        ({"time_limit_ms": "1000"}, None), ({"memory_limit_mb": "512"}, None), ({"judge_mode": "float"}, None),
        ({"solution_source": "int main(){}"}, None), ({"solution_language": "c"}, None),
    ]:
        set_check(pid, AC)
        r = admin.post(url, headers=JSON, data=data, files=files)
        assert any("「ACチェック済み」を外しました" in m for _, m in r.json()["messages"]), data
        assert check_status(pid) == "", data
    # チェック中に変えたときは、終わるのを待たずに外す。もう一度頼むとやり直す
    set_check(pid, JUDGING)
    admin.post(url, data={"time_limit_ms": "3000"})
    assert check_status(pid) == ""
    admin.post(url, data={"check": "1"})
    assert check_status(pid) == WJ


def test_confirm_before_publishing_unchecked_problems(admin):
    cid = new_contest(admin, "公開前のコンテスト", visible=False)
    checked, unchecked = new_problem(admin, cid, "A", "確認した問題"), new_problem(admin, cid, "B", "未確認の問題")
    set_check(checked, AC, total=1, time_ms=0, memory_kb=0, message="")

    def visible() -> bool:
        with SessionLocal() as db:
            return db.get(Contest, cid).visible

    def save(**data):
        return admin.post(f"/admin/contests/{cid}", data={"name": "公開前のコンテスト", "penalty_minutes": "7", **data})

    # AC チェックが済んでいない問題があれば、ほかの設定だけを保存して確認画面を出す
    r = save(visible="on")
    assert r.url.path == f"/admin/contests/{cid}/publish" and not visible()
    assert "未確認の問題" in r.text and "確認した問題" not in r.text and "ACチェック未完了" in r.text
    with SessionLocal() as db:
        assert db.get(Contest, cid).penalty_minutes == 7
    r = admin.post(f"/admin/contests/{cid}/publish")
    assert "を公開しました" in r.text and visible()
    # 公開した後の保存では確認しない。公開中に確認画面を開いても、管理画面に戻るだけ
    assert save(visible="on").url.path == f"/admin/contests/{cid}" and visible()
    assert admin.get(f"/admin/contests/{cid}/publish").url.path == f"/admin/contests/{cid}"
    # 全部の問題が済んでいれば、そのまま公開する
    assert not save().is_error and not visible()
    set_check(unchecked, AC, total=1, time_ms=0, memory_kb=0, message="")
    assert "すべての問題がACチェック済み" in admin.get(f"/admin/contests/{cid}/publish").text
    assert save(visible="on").url.path == f"/admin/contests/{cid}" and visible()
    r = TestClient(app).post(f"/admin/contests/{cid}/publish", follow_redirects=False)
    assert r.headers["location"] == "/admin/login"

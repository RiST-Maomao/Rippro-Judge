"""お知らせ・質問、順位表の凍結、解説、練習提出、問題のコピー、人数上限、アカウント設定のテスト。"""
import html
import re
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import config
from app.contest import freeze_time, is_frozen
from app.db import SessionLocal
from app.judge.languages import LANGUAGES
from app.judge.worker import claim_next
from app.main import app
from app.models import AC, IE, WA, WJ, Clarification, Contest, Problem, ProblemAsset, Submission, Team, Testcase, User
from app.timeutil import to_epoch_ms, to_input_value, utcnow
from test_app import PNG_1PX, admin, case, create_team, new_contest, new_problem, submit, user_client  # noqa: F401


NOW = utcnow()  # 経過時間を正確に確かめられるよう、時刻は全てここからの分で指定する


def configure(cid, start=-60, end=None, **values):
    """コンテストの時刻（NOW からの分）と設定を直接書き換える。"""
    with SessionLocal() as db:
        contest = db.get(Contest, cid)
        contest.start_at = NOW + timedelta(minutes=start)
        contest.end_at = None if end is None else NOW + timedelta(minutes=end)
        for k, v in values.items():
            setattr(contest, k, v)
        db.commit()


def add_submission(pid, team_name, status, minutes_ago) -> int:
    with SessionLocal() as db:
        contest_id = db.get(Problem, pid).contest_id
        team_id = db.scalars(select(Team.id).where(Team.contest_id == contest_id, Team.name == team_name)).one()
        sub = Submission(team_id=team_id, problem_id=pid, language="cpp", source=f"// {team_name} のコード",
                         status=status, submitted_at=NOW - timedelta(minutes=minutes_ago))
        db.add(sub)
        db.commit()
        return sub.id


def standings_rows(client, cid, query="") -> list[str]:
    """順位表の本文を、チームごとの文字列（タグなし）にして返す。"""
    body = client.get(f"/contests/{cid}/standings{query}").text.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
    return [" ".join(re.sub(r"<[^>]+>", " ", row).split()) for row in body.split("</tr>") if row.strip()]


def test_register_page_shows_form():
    # コンテストを指定しないページなので、コンテストの受付設定に関係なく登録できる
    page = TestClient(app).get("/register").text
    assert 'action="/register"' in page and "締め切られています" not in page


# ---------- お知らせ・質問 ----------

def test_questions_are_visible_only_to_the_right_people(admin):
    cid = new_contest(admin, "質問のコンテスト")
    pid = new_problem(admin, cid, "A", "質問される問題")
    other_pid = new_problem(admin, new_contest(admin, "質問とは別のコンテスト"), "A", "別コンテストの問題")
    asker, mate, rival = (user_client(f"q-{n}@example.com", n) for n in ("Asker", "Mate", "Rival"))
    guest = TestClient(app)
    mate.post(f"/contests/{cid}/team/join", data={"join_code": create_team(asker, cid, "質問チーム")})
    url, admin_url = f"/contests/{cid}/clarifications", f"/admin/contests/{cid}/clarifications"
    status_url = f"/api/contests/{cid}/status"

    # チームに入っていなければ質問できない
    assert "質問するにはこのコンテストでチームを" in rival.post(url, data={"body": "x"}).text
    create_team(rival, cid, "ライバル")
    assert "文字で入力してください" in asker.post(url, data={"body": "  \r\n "}).text

    asker.post(url, data={"body": "N は 0 も <b>ありえますか</b>", "problem_id": str(pid)})
    asker.post(url, data={"body": "二つ目の質問", "problem_id": str(other_pid)})
    with SessionLocal() as db:
        first, second = db.scalars(select(Clarification).where(Clarification.contest_id == cid).order_by(Clarification.id))
        assert (first.problem_id, second.problem_id) == (pid, None)  # 別のコンテストの問題は選べない

    # 未回答のうちは、同じチームと管理者にだけ見える
    for client in (asker, mate):
        page = client.get(url).text
        assert "N は 0 も &lt;b&gt;ありえますか" in page and "回答を待っています" in page
    assert "ありえますか" not in rival.get(url).text and "ありえますか" not in guest.get(url).text
    assert "質問チーム" in admin.get(admin_url).text
    assert admin.get(status_url).json()["unanswered"] == 2
    assert "未回答の質問 2 件" in admin.get("/admin").text

    # チームにだけ回答すると、ほかのチームには届かない
    answer = {"answer": "いいえ、1 以上です。"}
    assert "質問したチームにだけ表示" in admin.post(f"/admin/clarifications/{first.id}/answer", data=answer).text
    assert "1 以上です" in mate.get(url).text and "1 以上です" not in rival.get(url).text
    assert len(mate.get(status_url).json()["published"]) == 1
    assert rival.get(status_url).json() | {"now": 0} == {
        "phase": "running", "now": 0, "target": None, "published": [], "unanswered": None,
    }

    # 全員に公開すると見えるようになるが、どのチームの質問かは分からない
    admin.post(f"/admin/clarifications/{first.id}/answer", data=answer | {"is_public": "on"})
    for client in (rival, guest):
        page = client.get(url).text
        assert "1 以上です" in page and "質問チーム" not in page and "Asker" not in page
        assert "二つ目の質問" not in page
    assert admin.get(status_url).json()["unanswered"] == 1

    # 参加者は回答・お知らせ・削除ができない
    for path in (f"/admin/clarifications/{second.id}/answer", f"/admin/contests/{cid}/announcements",
                 f"/admin/clarifications/{second.id}/delete"):
        r = asker.post(path, data={"answer": "x", "body": "x"}, follow_redirects=False)
        assert r.headers["location"] == "/admin/login"

    # 終了後は質問できない
    configure(cid, end=-1)
    assert "質問は受け付けていません" in asker.post(url, data={"body": "終了後の質問"}).text


def test_announcement_does_not_reveal_problems_before_start(admin):
    cid = new_contest(admin, "お知らせのコンテスト", start_minutes=60)
    pid = new_problem(admin, cid, "A", "まだ秘密の問題")
    r = admin.post(f"/admin/contests/{cid}/announcements", data={"body": "開始を 10 分遅らせます", "problem_id": str(pid)})
    assert "お知らせを出しました" in r.text
    member = user_client("announce@example.com", "Member")
    create_team(member, cid, "お知らせチーム")
    for path in (f"/contests/{cid}", f"/contests/{cid}/clarifications"):
        page = member.get(path).text
        assert "開始を 10 分遅らせます" in page and "まだ秘密の問題" not in page
    status = member.get(f"/api/contests/{cid}/status").json()
    with SessionLocal() as db:
        assert (status["phase"], status["target"]) == ("before", to_epoch_ms(db.get(Contest, cid).start_at))
    configure(cid, start=-1)
    assert "まだ秘密の問題" in member.get(f"/contests/{cid}/clarifications").text

    # 削除すると参加者からも見えなくなる。非公開のコンテストの状態は取得できない
    with SessionLocal() as db:
        item_id = db.scalars(select(Clarification.id).where(Clarification.contest_id == cid)).one()
    admin.post(f"/admin/clarifications/{item_id}/delete")
    assert "遅らせます" not in member.get(f"/contests/{cid}").text
    configure(cid, visible=False)
    assert member.get(f"/api/contests/{cid}/status").status_code == 404
    assert admin.get(f"/api/contests/{cid}/status").status_code == 200


# ---------- 順位表の凍結 ----------

def test_frozen_standings_hide_results_until_revealed(admin):
    cid = new_contest(admin, "凍結のコンテスト")
    p1, p2 = new_problem(admin, cid, "A"), new_problem(admin, cid, "B")
    lead, chase = user_client("lead@example.com", "Lead"), user_client("chase@example.com", "Chase")
    create_team(lead, cid, "先行")
    create_team(chase, cid, "追い上げ")
    with SessionLocal() as db:  # 提出より前に登録したことにする
        db.execute(update(Team).where(Team.contest_id == cid).values(created_at=NOW - timedelta(hours=3)))
        db.commit()
    add_submission(p1, "先行", AC, 100)
    add_submission(p1, "追い上げ", WA, 90)
    # 凍結（終了の 30 分前 = 20 分前）より後の提出
    add_submission(p1, "追い上げ", AC, 15)
    add_submission(p2, "追い上げ", WA, 12)
    add_submission(p2, "追い上げ", AC, 11)
    configure(cid, start=-120, end=10, freeze_minutes=30)

    frozen = ["1 先行 100 20:00 100 20:00", "2 追い上げ 0 (1) ?×1 ?×2"]
    final = ["1 追い上げ 200 1:59:00 (2) 100 (1) 1:45:00 100 (1) 1:49:00", "2 先行 100 20:00 100 20:00"]
    assert standings_rows(chase, cid) == frozen
    # 管理者も既定では参加者と同じ表示。最新の結果は管理者が ?live=1 を付けたときだけ
    assert standings_rows(admin, cid) == frozen
    assert standings_rows(admin, cid, "?live=1") == final
    assert standings_rows(chase, cid, "?live=1") == frozen

    # 終了しても、公開するまでは凍結したまま。公開できるのは管理者だけ
    configure(cid, start=-130, end=-0.5, freeze_minutes=20)
    reveal_url = f"/admin/contests/{cid}/standings/reveal"
    assert standings_rows(chase, cid)[1].startswith("2 追い上げ 0")
    assert chase.post(reveal_url, data={"reveal": "1"}, follow_redirects=False).headers["location"] == "/admin/login"
    assert standings_rows(chase, cid)[1].startswith("2 追い上げ 0")
    assert "最終結果を公開しました" in admin.post(reveal_url, data={"reveal": "1"}).text
    assert standings_rows(chase, cid)[0].startswith("1 追い上げ 200")
    admin.post(reveal_url, data={"reveal": "0"})
    assert standings_rows(chase, cid)[1].startswith("2 追い上げ 0")


def test_freeze_time_rules():
    now = utcnow()
    hour, minute = timedelta(hours=1), timedelta(minutes=1)
    c = Contest(start_at=now - hour, end_at=now + 10 * minute, freeze_minutes=0, revealed_at=None)
    assert freeze_time(c) is None and not is_frozen(c, now)  # 0 分なら凍結しない
    c.freeze_minutes = 30
    assert freeze_time(c) == now - 20 * minute and is_frozen(c, now)
    assert not is_frozen(c, now - 21 * minute)
    c.revealed_at = now
    assert not is_frozen(c, now + minute)
    c.end_at = now + 5 * hour  # 公開後に延長したら、新しい凍結時刻でまた凍結する
    assert not is_frozen(c, now) and is_frozen(c, now + 4.8 * hour)
    c.freeze_minutes = 1000  # コンテストより長ければ最初から凍結
    assert freeze_time(c) == c.start_at
    c.end_at = None  # 終了時刻が無ければ凍結しない
    assert freeze_time(c) is None and not is_frozen(c, now)


# ---------- 終了後: 練習提出と解説 ----------

def test_practice_submissions_after_the_end(admin):
    cid = new_contest(admin, "練習のコンテスト")
    pid = new_problem(admin, cid, "A", "練習の問題")
    early, late = user_client("early@example.com", "Early"), user_client("late@example.com", "Late")
    create_team(early, cid, "参加したチーム")
    with SessionLocal() as db:
        db.execute(update(Team).where(Team.contest_id == cid).values(created_at=NOW - timedelta(hours=2)))
        db.commit()
    configure(cid, start=-60, end=-5)

    # 設定のチェックを外すと、終了後に提出できない
    assert "終了したため提出できません" in early.get(f"/problems/{pid}").text
    assert "コンテスト時間外" in submit(early, pid).text

    configure(cid, start=-60, end=-5, practice_open=True)
    assert "練習できます" in early.get("/").text
    assert "練習として採点され" in early.get(f"/problems/{pid}").text
    create_team(late, cid, "後から来たチーム")
    for client in (early, late):
        assert "順位表には反映されません" in submit(client, pid).text
    assert ">練習<" in early.get(f"/contests/{cid}/submissions").text
    with SessionLocal() as db:
        db.execute(update(Submission).where(Submission.problem_id == pid).values(status=AC))
        db.commit()
    # 練習は順位表に影響せず、終了後に作ったチームも載らない。問題一覧の AC には反映される
    assert standings_rows(early, cid) == ["1 参加したチーム 0"]
    assert "v-ac" in early.get(f"/contests/{cid}/problems").text


def test_practice_is_open_by_default(admin):
    r = admin.post("/admin/contests/new", data={"name": "既定の設定のコンテスト"})
    assert re.search(r'name="practice_open" checked', r.text)


def test_submit_page_shows_input_and_output_from_the_start(admin):
    cid = new_contest(admin, "コードテストのコンテスト")
    pid = new_problem(admin, cid, "A")
    tester = user_client("tester@example.com", "Tester")
    create_team(tester, cid, "試す人")
    submit_page, problem_page = (tester.get(path).text for path in (f"/contests/{cid}/submit", f"/problems/{pid}"))
    assert "<h1>コードテスト・提出</h1>" in submit_page
    assert re.search(r'class="custom-run"\s*>', submit_page) and "data-custom-stdout" in submit_page
    assert "data-toggle-custom" not in submit_page
    # 問題ページでは、「自由入力で実行」を押すまで閉じておく
    assert re.search(r'class="custom-run" hidden\s*>', problem_page) and "data-custom-stdout" not in problem_page
    assert "data-toggle-custom" in problem_page


def test_running_contest_is_judged_before_practice(admin):
    ended, running = new_contest(admin, "終わったコンテスト"), new_contest(admin, "開催中のコンテスト")
    old_pid, new_pid = new_problem(admin, ended, "A"), new_problem(admin, running, "A")
    solver = user_client("solver@example.com", "Solver")
    create_team(solver, ended, "練習組")
    create_team(solver, running, "本番組")
    configure(ended, end=-30, practice_open=True)
    configure(running, end=60)
    with SessionLocal() as db:  # ほかのテストの提出が残っていると順番を確かめられない
        db.execute(update(Submission).where(Submission.status == WJ).values(status=IE))
        db.commit()
    rejudged = add_submission(old_pid, "練習組", WJ, 40)  # 開催中だった提出のリジャッジは練習扱いにしない
    practice = add_submission(old_pid, "練習組", WJ, 3)
    first, second = add_submission(new_pid, "本番組", WJ, 2), add_submission(new_pid, "本番組", WJ, 1)
    assert [claim_next() for _ in range(5)] == [rejudged, first, second, practice, None]


def test_editorial_is_hidden_until_the_end(admin):
    cid = new_contest(admin, "解説のコンテスト")
    pid = new_problem(admin, cid, "A", "解説のある問題", statement="![図](fig.png)", editorial="**貪欲法** で解けます。\n\n![](hint.png)")
    plain = new_problem(admin, cid, "B", "解説のない問題")
    admin.post(f"/admin/problems/{pid}", files=[
        ("images", (name, PNG_1PX, "image/png")) for name in ("fig.png", "hint.png")
    ])
    reader = user_client("reader@example.com", "Reader")
    url = f"/problems/{pid}/editorial"

    # 開催中: 本文もリンクも、解説にだけ使う画像も参加者には見えない
    assert reader.get(url).status_code == 404
    for path in (f"/problems/{pid}", f"/contests/{cid}/problems"):
        assert "editorial" not in reader.get(path).text
    assert reader.get(f"/problems/{pid}/assets/fig.png").status_code == 200
    assert reader.get(f"/problems/{pid}/assets/hint.png").status_code == 404
    assert "参加者には表示されません" in admin.get(url).text

    configure(cid, end=-1)
    assert "<strong>貪欲法</strong> で解けます" in reader.get(url).text
    assert reader.get(f"/problems/{pid}/assets/hint.png").status_code == 200
    for path in (f"/problems/{pid}", f"/contests/{cid}/problems"):
        assert url in reader.get(path).text
    assert reader.get(f"/problems/{plain}/editorial").status_code == 404


def test_everyones_submissions_are_visible_after_the_end(admin):
    cid = new_contest(admin, "振り返りのコンテスト")
    p1, p2 = new_problem(admin, cid, "A", "一問目"), new_problem(admin, cid, "B", "二問目")
    writer, viewer = user_client("writer@example.com", "Writer"), user_client("viewer@example.com", "Viewer")
    guest = TestClient(app)
    create_team(writer, cid, "書いたチーム")
    own = int(str(submit(writer, p1).url).rsplit("/", 1)[1])
    solved, wrong = add_submission(p1, "書いたチーム", AC, 9), add_submission(p2, "書いたチーム", WA, 8)
    page = f"/contests/{cid}/submissions/all"

    def listed(client, query="") -> set[int]:
        return {int(i) for i in re.findall(r'href="/submissions/(\d+)"', client.get(page + query).text)}

    # 開催中と、終了しても順位表の最終結果を発表するまでは見られない
    for settings in ({"end": 5}, {"end": -1, "freeze_minutes": 30}, {"end": None}, {"end": -1, "visible": False}):
        configure(cid, **{"freeze_minutes": 0, "visible": True, **settings})
        assert viewer.get(page).status_code == 404 and viewer.get(f"/submissions/{solved}").status_code == 404
        assert page not in viewer.get(f"/contests/{cid}").text
    configure(cid, end=-1, freeze_minutes=30, visible=True)
    admin.post(f"/admin/contests/{cid}/standings/reveal", data={"reveal": "1"})
    assert listed(viewer) == {own, solved, wrong}

    configure(cid, end=-1, freeze_minutes=0)
    assert page in viewer.get(f"/contests/{cid}").text and page in viewer.get(f"/problems/{p1}").text
    assert listed(viewer, f"?problem_id={p1}") == {own, solved}
    assert listed(viewer, "?ac=1") == listed(viewer, f"?problem_id={p1}&ac=1") == {solved}
    assert "条件に合う提出はありません" in viewer.get(f"{page}?problem_id={p2}&ac=1").text
    assert "// 書いたチーム のコード" in viewer.get(f"/submissions/{solved}").text
    # 提出した人の名前は、ほかのチームには出さない。再提出のボタンも出さない
    assert "提出者: Writer" in writer.get(f"/submissions/{own}").text
    assert "提出者" not in viewer.get(f"/submissions/{own}").text
    assert "編集して再提出" not in viewer.get(f"/submissions/{own}").text
    # ログインしていない人には見せない
    assert guest.get(page, follow_redirects=False).headers["location"] == "/login"
    assert guest.get(f"/submissions/{solved}").status_code == 404


def test_resubmit_loads_only_own_code(admin):
    cid = new_contest(admin, "再提出のコンテスト")
    pid, other = new_problem(admin, cid, "A"), new_problem(admin, cid, "B")
    mine, theirs = user_client("mine@example.com", "Mine"), user_client("theirs@example.com", "Theirs")
    create_team(mine, cid, "自分")
    create_team(theirs, cid, "相手")
    sid = add_submission(pid, "自分", WA, 1)
    link = f"/problems/{pid}?from={sid}"
    assert link in mine.get(f"/submissions/{sid}").text
    assert "// 自分 のコード</textarea>" in mine.get(link).text
    # 他のチームの提出番号や、別の問題の提出番号を指定しても中身は出ない
    assert "のコード</textarea>" not in theirs.get(link).text
    assert "のコード</textarea>" not in mine.get(f"/problems/{other}?from={sid}").text
    assert mine.get(f"/problems/{pid}?from=99999999").status_code == 200


# ---------- 管理: 設定・問題のコピー ----------

def test_contest_settings_are_saved(admin):
    cid = new_contest(admin, "設定のコンテスト")
    start = utcnow()
    form = {"name": "設定のコンテスト", "start_at": to_input_value(start), "end_at": to_input_value(start + timedelta(hours=2)),
            "registration_open": "on", "penalty_minutes": "5",
            "freeze_minutes": "30", "max_team_size": "3", "practice_open": "on"}
    assert "凍結されません" not in admin.post(f"/admin/contests/{cid}", data=form).text
    with SessionLocal() as db:
        c = db.get(Contest, cid)
        assert (c.freeze_minutes, c.max_team_size, c.practice_open, c.visible) == (30, 3, True, True)  # 公開したまま
    page = admin.get(f"/contests/{cid}").text
    assert "30 分前から順位表を凍結" in page and "最大 3 人" not in page  # 人数はログインしている人の案内に出る
    assert "順位表は凍結されません" in admin.post(f"/admin/contests/{cid}", data=form | {"end_at": ""}).text


def test_copy_problem_to_another_contest(admin):
    src, dst = new_contest(admin, "コピー元"), new_contest(admin, "コピー先")
    pid = new_problem(admin, src, "C", "使い回す問題", statement="本文 ![](fig.png)", constraints="$N \\le 5$",
                      editorial="解説文", points="300", judge_mode="float", float_tolerance="1e-9",
                      solution_language="python", solution_source="print(2)", generator_source="print(num(1, 5))",
                      **case(1, "sample1", "1", "2", kind="sample", note="説明"), **case(2, "big", "", "15"))
    with SessionLocal() as db:
        big = db.scalars(select(Testcase).where(Testcase.problem_id == pid, Testcase.name == "big")).one()
        big.input_data, big.generated = b"\x00\xff7 8\n", True
        db.get(Problem, pid).solution_status, db.get(Problem, pid).solution_result = AC, {"total": 2}
        db.commit()
    admin.post(f"/admin/problems/{pid}", files=[("images", ("fig.png", PNG_1PX, "image/png"))])
    assert "コピー先" in admin.get(f"/admin/problems/{pid}").text

    r = admin.post(f"/admin/problems/{pid}/copy", data={"contest_id": str(dst)})
    assert "「コピー先」に問題 C をコピーしました" in r.text and "既に問題 C があります" not in r.text
    with SessionLocal() as db:
        old = db.get(Problem, pid)
        new = db.scalars(select(Problem).where(Problem.contest_id == dst)).one()
        assert str(r.url).endswith(f"/admin/problems/{new.id}")
        assert (old.solution_status, new.solution_status, new.solution_result) == (AC, "", None)  # AC チェックはやり直す
        skip = {"id", "contest_id", "solution_status", "solution_result"}
        for column in Problem.__table__.columns.keys():  # 列を増やしたときのコピー漏れにも気付けるように全列を比べる
            assert column in skip or getattr(new, column) == getattr(old, column), column
        columns = [k for k in Testcase.__table__.columns.keys() if k not in ("id", "problem_id")]
        cases = lambda p: sorted([getattr(c, k) for k in columns] for c in p.testcases)  # noqa: E731
        assert cases(new) == cases(old) and len(cases(old)) == 2
        assert [(a.name, a.content_type, a.data) for a in new.assets] == [("fig.png", "image/png", PNG_1PX)]
        new_id = new.id
    assert "既に問題 C があります" in admin.post(f"/admin/problems/{pid}/copy", data={"contest_id": str(dst)}).text

    # コピー先を消しても、元の問題には影響しない
    admin.post(f"/admin/problems/{new_id}/delete")
    with SessionLocal() as db:
        assert len(db.scalars(select(Testcase.id).where(Testcase.problem_id == pid)).all()) == 2
        assert len(db.scalars(select(ProblemAsset.id).where(ProblemAsset.problem_id == pid)).all()) == 1


# ---------- チームの人数上限・アカウント ----------

def test_team_size_limit(admin):
    cid = new_contest(admin, "人数制限のコンテスト")
    a, b, c = (user_client(f"size-{n}@example.com", n) for n in "ABC")
    code = create_team(a, cid, "定員のあるチーム")
    configure(cid, max_team_size=2)
    assert "参加しました" in b.post(f"/contests/{cid}/team/join", data={"join_code": code}).text
    assert "上限（2 人）" in c.post(f"/contests/{cid}/team/join", data={"join_code": code}).text
    configure(cid, max_team_size=0)  # 0 なら制限なし
    assert "参加しました" in c.post(f"/contests/{cid}/team/join", data={"join_code": code}).text


def test_account_settings():
    c = user_client("account@example.com", "変更前")
    assert TestClient(app).get("/account", follow_redirects=False).headers["location"] == "/login"
    assert 'value="変更後"' in c.post("/account/name", data={"name": " 変更後 "}).text
    assert "文字で入力してください" in c.post("/account/name", data={"name": " "}).text

    new = {"current": "pass1234", "password": "new-pass", "confirm": "new-pass"}
    for wrong, message in [({"current": "bad"}, "現在のパスワードが違います"), ({"confirm": "typo-pass"}, "一致しません"),
                           ({"password": "abc", "confirm": "abc"}, "6 文字以上")]:
        assert message in c.post("/account/password", data=new | wrong).text
    login = lambda pw: TestClient(app).post("/login", data={"email": "account@example.com", "password": pw}).status_code  # noqa: E731
    assert login("pass1234") == 200  # 失敗したときは変わっていない
    assert "パスワードを変更しました" in c.post("/account/password", data=new).text
    assert (login("pass1234"), login("new-pass")) == (400, 200)


def _editor_template(page: str, lang="cpp") -> str:
    """提出フォームで、その言語のエディタに最初から入るコード。"""
    return html.unescape(re.search(rf'<option value="{lang}"[^>]*? data-template="([^"]*)"', page)[1])


def test_code_templates(admin):
    cid = new_contest(admin, "ひな形のコンテスト")
    pid = new_problem(admin, cid, "A", "ひな形の問題")
    configure(cid)
    c, other = (user_client(f"template-{n}@example.com", n) for n in ("a", "b"))
    for client, team in [(c, "ひな形を変えるチーム"), (other, "ひな形を変えないチーム")]:
        create_team(client, cid, team)
    pages = [f"/contests/{cid}/submit", f"/problems/{pid}"]
    default, python = LANGUAGES["cpp"].template, LANGUAGES["python"].template
    macro = '\n#define rep(i, n) for (int i = 0; i < (n); i++)\n#define S "a&b"\n\nint main() {\n\trep(i, 3) {}\n}\n'
    save = lambda **codes: c.post("/account/templates", data={"language": [*codes], "source": [*codes.values()]})  # noqa: E731

    assert [_editor_template(c.get(url).text) for url in pages] == [default] * 2
    # ブラウザは改行を CRLF で送る。変えていない言語は、もとのひな形のままにする
    page = save(cpp=macro.replace("\n", "\r\n"), python=python.replace("\n", "\r\n"), unknown="x").text
    assert "ひな形を保存しました" in page and page.count("（変更済み）") == 1
    assert re.search(r'<option value="cpp"[^>]* data-syntax="1"', page) and "code_editor.js" in page  # 設定の画面でも構文チェックが動く
    assert ">\n" + html.escape(macro).replace("&#x27;", "&#39;").replace("&quot;", "&#34;") + "</textarea>" in page  # 先頭の改行も残る
    assert [_editor_template(c.get(url).text) for url in pages] == [macro] * 2
    assert _editor_template(c.get(pages[0]).text, "python") == python
    assert _editor_template(other.get(pages[0]).text) == default  # ほかの人には影響しない
    with SessionLocal() as db:
        assert db.scalars(select(User).where(User.name == "a", User.email.like("template-%"))).one().code_templates == {"cpp": macro}

    # 大きすぎるときは保存せず、入力した内容は画面に残す
    r = save(cpp="// 長い\n" + "x" * config.MAX_SOURCE_BYTES, python="print(1)")
    assert r.status_code == 400 and "ひな形が大きすぎます" in r.text and "// 長い" in r.text and "print(1)</textarea>" in r.text
    assert _editor_template(c.get(pages[0]).text) == macro

    save(cpp="")  # 何も書かれていない状態から始めることもできる
    assert _editor_template(c.get(pages[0]).text) == ""
    assert "（変更済み）" not in save(cpp=default).text  # もとのひな形に戻す
    assert _editor_template(c.get(pages[0]).text) == default
    assert TestClient(app).post("/account/templates", follow_redirects=False).headers["location"] == "/login"


def test_names_do_not_break_confirmation(admin):
    """名前に ' が入っていても、必ず確認が出る。"""
    cid = new_contest(admin, "確認のコンテスト")
    c = user_client("quote@example.com", "O'Brien")
    c.post(f"/contests/{cid}/team/create", data={"team_name": "Let's AC"})
    page = admin.get(f"/admin/contests/{cid}/teams").text
    assert "O&#39;Brien" in page and "Let&#39;s AC" in page
    assert set(re.findall(r'onsubmit="([^"]*)"', page)) == {"return confirm(this.dataset.confirm)"}

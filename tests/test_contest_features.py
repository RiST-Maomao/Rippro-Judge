"""お知らせ・質問、順位表の凍結、解説、練習提出、問題のコピー、人数上限、アカウント設定のテスト。"""
import html
import io
import json
import re
import urllib.error
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import auth, config, mail
from app.contest import freeze_time, is_frozen
from app.db import SessionLocal
from app.judge.languages import LANGUAGES
from app.judge.worker import claim_next
from app.main import app
from app.models import AC, IE, WA, WJ, Clarification, Contest, PasswordRequest, Problem, ProblemAsset, Submission, Team, Testcase, User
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
    assert "未回答の質問 2 件" in admin.get("/admin").text
    assert admin.get(status_url).json()["unanswered"] == 2
    # コンテストの中のメニューは参加者と同じで、「お知らせ・質問」から質問に回答できる
    def nav(client):
        menu = client.get(f"/contests/{cid}/problems").text.split("<nav")[1].split("</nav>")[0]
        return re.findall(r"<a [^>]*>([^<]+?) *<", menu)

    assert nav(admin) == [name for name in nav(asker) if name != "チームの提出"] and "お知らせ・質問" in nav(admin)
    assert f'href="/admin/contests/{cid}/clarifications"' in admin.get(f"/contests/{cid}/problems").text
    # 外のメニューの「リクエスト・質問」には、全コンテストの分がまとまって出る
    waiting = admin.get("/admin/inbox/count").json()["count"]
    inbox = admin.get("/admin/inbox").text
    assert waiting >= 2 and f"data-inbox-badge >{waiting}</span>" in inbox
    assert "質問のコンテスト の質問（2）" in inbox and "N は 0 も &lt;b&gt;ありえますか" in inbox and "Asker" in inbox
    assert "data-inbox-badge" not in asker.get(url).text
    assert asker.get("/admin/inbox/count").status_code == 403
    assert asker.get("/admin/inbox", follow_redirects=False).headers["location"] == "/admin/login"

    # チームにだけ回答すると、ほかのチームには届かない
    answer = {"answer": "いいえ、1 以上です。"}
    assert "質問したチームにだけ表示" in admin.post(f"/admin/clarifications/{first.id}/answer", data=answer).text
    assert "1 以上です" in mate.get(url).text and "1 以上です" not in rival.get(url).text
    assert len(mate.get(status_url).json()["published"]) == 1
    assert rival.get(status_url).json() | {"now": 0} == {
        "phase": "running", "now": 0, "target": None, "published": [], "unanswered": None,
    }

    # 全員に公開すると見えるようになるが、どのチームの質問かは分からない
    r = admin.post(f"/admin/clarifications/{first.id}/answer", data=answer | {"is_public": "on", "inbox": "1"})
    assert r.url.path == "/admin/inbox" and "N は 0 も" not in r.text and "二つ目の質問" in r.text
    for client in (rival, guest):
        page = client.get(url).text
        assert "1 以上です" in page and "質問チーム" not in page and "Asker" not in page
        assert "二つ目の質問" not in page
    assert admin.get(status_url).json()["unanswered"] == 1
    assert admin.get("/admin/inbox/count").json()["count"] == waiting - 1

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
    assert "練習できます" in early.get("/contests").text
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


def _login(login, password) -> int:
    return TestClient(app).post("/login", data={"login": login, "password": password}).status_code


def test_home_page():
    c = TestClient(app)
    page = c.get("/").text
    assert "はじめかた" in page and 'href="/register"' in page and 'href="/contests"' in page
    for name in ("top.css", "top.js"):
        assert c.get(f"/static/{name}").status_code == 200
    page = c.post("/register", data={"agree": "1", "email": "home@example.com", "name": "ホーム確認", "password": "pass1234"})
    assert page.url.path == "/contests"  # 登録・ログインの後は、参加するコンテストを選ぶ画面へ
    assert c.get("/problems").url.path != "/"
    page = c.post("/logout")
    assert page.url.path == "/" and "アカウント作成" in page.text


def test_terms_and_privacy(monkeypatch):
    c = TestClient(app)
    page = c.get("/register").text
    for path, title in (("/terms", "利用規約"), ("/privacy", "プライバシーポリシー")):
        assert page.count(f'href="{path}"') == 2  # 同意の欄とフッター
        assert f"<h1>{title}</h1>" in c.get(path).text and "部員に連絡してください" in c.get(path).text
    new = {"email": "agree@example.com", "name": "同意する人", "password": "pass1234"}
    r = c.post("/register", data=new)  # 画面を通さずに送っても、同意が無ければ作れない
    assert r.status_code == 400 and "同意が必要です" in r.text and 'value="agree@example.com"' in r.text
    assert _login("agree@example.com", "pass1234") == 400
    assert c.post("/register", data={**new, "agree": "1"}).url.path == "/contests"
    assert _login("agree@example.com", "pass1234") == 200
    monkeypatch.setattr(config, "CONTACT", "contact@example.com")
    assert all('href="mailto:contact@example.com"' in c.get(path).text for path in ("/terms", "/privacy"))


def test_icon_and_bookmark_hint():
    c = TestClient(app)
    page = c.post("/register", data={"agree": "1", "email": "bookmark@example.com", "name": "栞", "password": "pass1234"}).text
    assert "このサイトをブックマークできます" in page and "ブックマーク" not in c.get("/").text  # 作成した直後だけ
    icons = re.findall(r'<link rel="(?:icon|apple-touch-icon)" href="([^"]*)"', page)
    assert [c.get(url).headers["content-type"] for url in icons] == ["image/svg+xml", "image/png", "image/png"]


def test_login_with_name_or_email():
    c = user_client("by-name@example.com", "Login 太郎")
    assert "ユーザー名（メールアドレスでも可）" in TestClient(app).get("/login").text
    for login in ("Login 太郎", " login  太郎 ", "by-name@example.com", "By-Name@Example.com"):
        r = TestClient(app).post("/login", data={"login": login, "password": "pass1234"})
        assert r.status_code == 200 and "Login 太郎 さん、ようこそ" in r.text
    for login, password in (("Login 太郎", "wrong"), ("Login", "pass1234"), ("", "pass1234"), ("%", "pass1234")):
        assert _login(login, password) == 400

    # 同じ名前（大文字と小文字の違いだけも）と、メールアドレスの形の名前は、新しく付けられない
    other = user_client("by-name-2@example.com", "Login 次郎")
    user_client("upper@example.com", "ÉCOLE")
    assert _login("ÉCOLE", "pass1234") == 200
    for name, message in [("LOGIN 太郎", "既に使われています"), ("ÉCOLE", "既に使われています"), ("by-name@example.com", "形のユーザー名は使えません")]:
        new = {"agree": "1", "email": "by-name-3@example.com", "name": name, "password": "pass1234"}
        assert message in TestClient(app).post("/register", data=new).text
        assert message in other.post("/account/name", data={"current": "pass1234", "name": name}).text
    assert _login("by-name-3@example.com", "pass1234") == 400
    assert "を変更しました" in c.post("/account/name", data={"current": "pass1234", "name": "LOGIN 太郎"}).text  # 自分の名前の書き方は変えられる


def test_name_login_failures_per_day(admin):
    user_client("limited@example.com", "回数の人")
    guess = lambda login="回数の人", password="wrong": TestClient(app).post("/login", data={"login": login, "password": password})  # noqa: E731

    def yesterday():
        with SessionLocal() as db:
            db.execute(update(User).where(User.email == "limited@example.com").values(login_failed_on="2020-01-01"))
            db.commit()

    for left in (4, 3, 2, 1):
        assert f"今日はあと {left} 回" in guess().text
    r = guess()
    assert r.status_code == 400 and "今日はもうユーザー名ではログインできません" in r.text
    r = guess(password="pass1234")  # 正しいパスワードでも、その日は入れない
    assert r.status_code == 429 and "今日はもうユーザー名ではログインできません" in r.text
    # 日が変わると数え直す
    yesterday()
    assert "今日はあと 4 回" in guess().text

    # メールアドレスは数えないし、止めない。ログインできると数え直しになる
    assert [guess().status_code for _ in range(5)] == [400] * 4 + [429]
    r = guess("limited@example.com")
    assert r.status_code == 400 and "今日は" not in r.text
    assert guess(password="pass1234").status_code == 429
    assert guess("limited@example.com", "pass1234").status_code == 200
    assert "今日はあと 4 回" in guess().text
    assert guess(password="pass1234").status_code == 200
    assert "今日はあと 4 回" in guess().text
    assert "今日は" not in guess("いない人").text

    # パスワードを再設定しても、数え直しになる
    for _ in range(5):
        guess()
    assert guess(password="pass1234").status_code == 429
    TestClient(app).post("/password/request", data={"email": "limited@example.com", "message": "内線 1"})
    with SessionLocal() as db:
        uid = db.scalars(select(User.id).where(User.email == "limited@example.com")).one()
    admin.post(f"/admin/users/{uid}/password", data={"password": "renewed"})
    assert guess(password="renewed").status_code == 200


def test_login_with_name_shared_before_unique_names():
    """昔は同じ名前でも登録できた。その人たちは、パスワードで見分ける。"""
    with SessionLocal() as db:
        for n, password in enumerate(("first-pass", "second-pass", "same-pass", "same-pass")):
            db.add(User(email=f"shared-{n}@example.com", name="同じ名前", password_hash=auth.hash_password(password)))
        db.add(User(email="shared-4@example.com", name="shared-0@example.com", password_hash=auth.hash_password("fifth-pass")))
        db.commit()
    for n, password in enumerate(("first-pass", "second-pass")):
        c = TestClient(app)
        assert c.post("/login", data={"login": "同じ名前", "password": password}).status_code == 200
        assert f"shared-{n}@example.com" in c.get("/account").text
    for _ in range(6):  # 同じ名前のほかの人がログインしても、失敗には数えない
        assert _login("同じ名前", "first-pass") == 200
    assert _login("同じ名前", "second-pass") == 200
    r = TestClient(app).post("/login", data={"login": "同じ名前", "password": "same-pass"})
    assert r.status_code == 400 and "メールアドレスでログインしてください" in r.text
    assert [_login("shared-2@example.com", "same-pass"), _login("同じ名前", "wrong")] == [200, 400]
    # ほかの人のメールアドレスを名前にしていても、そのアドレスの人が優先される
    assert [_login("shared-0@example.com", "first-pass"), _login("shared-0@example.com", "fifth-pass")] == [200, 400]


def test_account_settings():
    user_client("taken@example.com", "先に登録した人")
    c = user_client("account@example.com", "変更前")
    for path in ("/account", "/account/email", "/account/name", "/account/password"):
        assert TestClient(app).get(path, follow_redirects=False).headers["location"] == "/login"
    assert c.get("/account/other").status_code == 404
    page = c.get("/account").text
    assert [f"{label}の変更</a>" in page for label in ("メールアドレス", "ユーザー名", "パスワード")] == [True] * 3

    # どれを変えるときも、今のパスワードが要る
    changes = {"email": {"email": " Changed@Example.com "}, "name": {"name": " 変更後 "},
               "password": {"password": "new-pass", "confirm": "new-pass"}}
    for item, values in changes.items():
        assert "パスワードを忘れた場合" in c.get(f"/account/{item}").text
        for current in ({}, {"current": "bad"}):
            r = c.post(f"/account/{item}", data=values | current)
            assert r.status_code == 400 and "現在のパスワードが違います" in r.text
    for item, wrong, message in [
        ("email", {"email": "taken@example.com"}, "既に登録されています"), ("email", {"email": "x"}, "形式が正しくありません"),
        ("name", {"name": " "}, "文字で入力してください"), ("password", {"password": "abc", "confirm": "abc"}, "6 文字以上"),
        ("password", {"password": "new-pass", "confirm": "typo-pass"}, "一致しません"),
    ]:
        assert message in c.post(f"/account/{item}", data={"current": "pass1234"} | wrong).text
    assert _login("account@example.com", "pass1234") == 200  # 失敗したときは変わっていない

    for item, values in changes.items():
        assert "を変更しました" in c.post(f"/account/{item}", data=values | {"current": "pass1234"}).text
    page = c.get("/account").text
    assert "changed@example.com" in page and "変更後" in page
    assert [_login("account@example.com", "new-pass"), _login("changed@example.com", "pass1234")] == [400, 400]
    assert _login("changed@example.com", "new-pass") == 200


def test_name_can_be_changed_three_times():
    c = user_client("rename@example.com", "改名 0")
    rename = lambda name, current="pass1234": c.post("/account/name", data={"current": current, "name": name})  # noqa: E731
    page = c.get("/account/name").text
    assert "あと <strong>3 回</strong>" in page
    assert '現在のユーザー名<input value="改名 0" disabled>' in page and '新しいユーザー名<input name="name" value=""' in page
    # 変わらなかったときは数えない
    for name, current in (("改名 1", "wrong"), ("改名 0", "pass1234"), ("", "pass1234"), ("x@example.com", "pass1234")):
        assert rename(name, current).status_code == 400
    assert "今と同じ" in rename("改名 0").text and "あと <strong>3 回</strong>" in c.get("/account/name").text
    for n in (1, 2, 3):
        assert "ユーザー名を変更しました" in rename(f"改名 {n}").text
        page = c.get("/account/name").text
        assert (f"あと <strong>{3 - n} 回</strong>" in page) == (n < 3)
    assert "もう変更できません" in page and 'name="current"' not in page
    r = rename("改名 4")
    assert r.status_code == 400 and "3 回までです" in r.text
    assert "改名 3" in c.get("/account").text and "改名 4" not in c.get("/account").text
    # ほかの項目は今までどおり変えられる
    assert "メールアドレスを変更しました" in c.post("/account/email", data={"current": "pass1234", "email": "renamed@example.com"}).text


@pytest.fixture
def outbox(monkeypatch):
    """送ったメール（宛先, 件名, 本文）。実際には送らない。"""
    sent = []
    monkeypatch.setattr(mail, "_send", lambda *args: sent.append(args))
    monkeypatch.setattr(mail, "_recent", {})
    return sent


def _link(message) -> str:
    """メールの本文のリンク（サイトの中のパス）。"""
    return re.search(rf"^{re.escape(config.SITE_URL)}(/\S+)$", message[2], re.M)[1]


def test_confirmation_mail(outbox, monkeypatch):
    # 確認メールは任意。送らなくても、リンクを開かなくても使える
    user_client("no-mail@example.com", "送らない人")
    assert outbox == []
    c = TestClient(app)
    r = c.post("/register", data={"agree": "1", "email": "mail@example.com", "name": "送る人", "password": "pass1234", "confirm_email": "1"})
    assert "確認メールを送りました" in r.text and [m[0] for m in outbox] == ["mail@example.com"]
    assert "確認済み" not in c.get("/account").text
    assert "続けて何度も送ることはできません" in c.post("/account/verify").text and len(outbox) == 1

    # メールアドレスを変えると、前のアドレスに送ったリンクは使えない
    old_link = _link(outbox[0])
    c.post("/account/email", data={"current": "pass1234", "email": "mail2@example.com"})
    assert outbox[1][0] == "mail2@example.com"
    assert "この確認リンクは使えません" in c.get(old_link).text and "確認済み" not in c.get("/account").text
    assert "この確認リンクは使えません" in c.get("/email/verify?token=broken").text
    assert "を確認しました" in TestClient(app).get(_link(outbox[1])).text  # ログインしていないブラウザで開いてもよい
    assert "確認済み" in c.get("/account").text

    monkeypatch.setattr(config, "ON_RENDER", True)  # 本番でメールの設定が無いとき
    assert "確認メール" not in TestClient(app).get("/register").text


def test_password_reset(outbox, monkeypatch):
    user_client("forgot@example.com", "忘れた人")
    c = TestClient(app)
    assert 'href="/password/forgot"' in c.get("/login").text
    assert "形式が正しくありません" in c.post("/password/forgot", data={"email": "x"}).text

    # 登録の無いアドレスには送らないが、画面では区別が付かない
    pages = [TestClient(app).post("/password/forgot", data={"email": e}).text.replace(e, "") for e in ("nobody@example.com", "forgot@example.com")]
    assert pages[0] == pages[1] and [m[0] for m in outbox] == ["forgot@example.com"]
    c.post("/password/forgot", data={"email": "Forgot@example.com"})
    assert len(outbox) == 1  # 続けては送らない

    link = _link(outbox[0])
    token = link.split("token=")[1]
    assert "forgot@example.com" in c.get(link).text and c.get(link).headers["Referrer-Policy"] == "no-referrer"
    data = {"token": token, "password": "reset-pass", "confirm": "reset-pass"}
    assert "一致しません" in c.post("/password/reset", data=data | {"confirm": "typo-pass"}).text
    assert "このリンクは使えません" in c.post("/password/reset", data=data | {"token": token[:-1]}).text
    assert _login("forgot@example.com", "pass1234") == 200
    assert "パスワードを再設定しました" in c.post("/password/reset", data=data).text
    assert (_login("forgot@example.com", "pass1234"), _login("forgot@example.com", "reset-pass")) == (400, 200)
    assert "このリンクは使えません" in c.post("/password/reset", data=data | {"password": "again-pass", "confirm": "again-pass"}).text  # 1 回だけ
    assert _login("forgot@example.com", "reset-pass") == 200

    # ログインしたまま忘れた人は、再設定するとアカウント設定に戻る
    c.post("/login", data={"login": "forgot@example.com", "password": "reset-pass"})
    with SessionLocal() as db:
        logged_in = auth.reset_token(db.scalars(select(User).where(User.email == "forgot@example.com")).one())
    r = c.post("/password/reset", data={"token": logged_in, "password": "third-pass", "confirm": "third-pass"})
    assert r.url.path == "/account" and _login("forgot@example.com", "third-pass") == 200

    # 期限が切れたリンクは使えない。確認メールのトークンを再設定には使えない
    with SessionLocal() as db:
        user = db.scalars(select(User).where(User.email == "forgot@example.com")).one()
        fresh, other_kind = auth.reset_token(user), auth.email_token(user)
        assert user.email_verified  # 届いたリンクを開いたので、確認済みになる
    assert "このリンクは使えません" in c.get(f"/password/reset?token={other_kind}").text
    assert "新しいパスワード（確認）" in c.get(f"/password/reset?token={fresh}").text
    monkeypatch.setattr(auth, "RESET_TOKEN_MINUTES", -1)
    assert "このリンクは使えません" in c.get(f"/password/reset?token={fresh}").text


def test_password_request(admin, outbox, monkeypatch):
    user_client("undelivered@example.com", "届かない人")
    c = TestClient(app)
    ask = lambda **kw: c.post("/password/request", data={  # noqa: E731
        "email": "undelivered@example.com", "message": "1 回生の <b>立命</b>"} | kw)
    waiting = lambda: admin.get("/admin/inbox/count").json()["count"]  # noqa: E731
    before = waiting()  # ほかのテストの質問が残っていることがある
    assert "使える連絡先を" in ask(message=" ").text
    assert waiting() == before

    # リクエストが無ければ、管理者でもパスワードを変えられない
    with SessionLocal() as db:
        uid = db.scalars(select(User.id).where(User.email == "undelivered@example.com")).one()
    assert "リクエストが無いので" in admin.post(f"/admin/users/{uid}/password", data={"password": "by-admin"}).text
    assert _login("undelivered@example.com", "pass1234") == 200
    assert "/password\"" not in admin.get("/admin/users").text

    assert "リクエストを送りました" in ask().text
    ask(message="連絡先を直しました")  # 送り直すと入れ替わる
    ask(email="typo@example.com")
    assert waiting() == before + 2
    page = admin.get("/admin/inbox").text
    assert "連絡先を直しました" in page and "1 回生の &lt;b&gt;立命&lt;/b&gt;" in page and "登録なし" in page
    assert TestClient(app).get("/admin/inbox", follow_redirects=False).headers["location"] == "/admin/login"

    # パスワードを変えると、そのリクエストは消える
    with SessionLocal() as db:
        typo = db.scalars(select(PasswordRequest.id).where(PasswordRequest.email == "typo@example.com")).one()
    assert "6 文字以上" in admin.post(f"/admin/users/{uid}/password", data={"password": "abc"}).text
    r = admin.post(f"/admin/users/{uid}/password", data={"password": "by-admin"})
    assert r.url.path == "/admin/inbox" and "連絡先を直しました" not in r.text
    assert _login("undelivered@example.com", "by-admin") == 200
    admin.post(f"/admin/users/{uid}/password", data={"password": "once-more"})  # 1 回のリクエストで変えられるのは 1 回だけ
    assert _login("undelivered@example.com", "by-admin") == 200
    TestClient(app).post(f"/admin/password-requests/{typo}/delete")  # 管理者でなければ消せない
    assert waiting() == before + 1
    admin.post(f"/admin/password-requests/{typo}/delete")
    assert waiting() == before

    # 本番でメールの設定が無いときは、最初から管理者へのリクエストに案内する
    monkeypatch.setattr(config, "ON_RENDER", True)
    r = c.get("/password/forgot")
    assert r.url.path == "/password/help" and "メールを送れません" in r.text
    assert "リクエストを送りました" in ask().text
    assert outbox == []


def test_suspend_user(admin):
    cid = new_contest(admin, "利用停止のコンテスト")
    pid = new_problem(admin, cid, "A", "停止される人の問題")
    c, mate = user_client("suspended@example.com", "停止される人"), user_client("mate-s@example.com", "同じチームの人")
    mate.post(f"/contests/{cid}/team/join", data={"join_code": create_team(c, cid, "停止チーム")})
    submit(c, pid, "print(1)")
    with SessionLocal() as db:
        uid = db.scalars(select(User.id).where(User.email == "suspended@example.com")).one()
        before = db.scalars(select(Submission.id).where(Submission.user_id == uid)).all()
    url, data = f"/admin/users/{uid}/suspend", {"reason": "<b>迷惑行為</b>", "confirm_name": "停止される人"}
    table = lambda: mate.get(f"/contests/{cid}/standings").text.split("<main")[1].split("</main>")[0]  # noqa: E731
    standings = table()
    assert "停止チーム" in standings

    # 管理者だけができる。理由とユーザー名が合わなければ止めない
    for path in (url, f"/admin/users/{uid}/unsuspend"):
        assert c.post(path, data=data, follow_redirects=False).headers["location"] == "/admin/login"
    page = admin.get(url).text
    assert "停止チーム" in page and "利用停止のコンテスト" in page and "前回の停止" not in page
    assert "理由を" in admin.post(url, data=data | {"reason": " "}).text
    r = admin.post(url, data=data | {"confirm_name": "別の人"})
    assert r.status_code == 400 and "ユーザー名が違います" in r.text and "&lt;b&gt;迷惑行為" in r.text
    assert _login("suspended@example.com", "pass1234") == 200

    assert "利用停止にしました" in admin.post(url, data=data).text
    page = admin.get("/admin/users").text
    assert "利用停止中（1）" in page and "&lt;b&gt;迷惑行為" in page

    # ログイン中でも、次の操作から何もできない。理由は本人には見せない
    test = {"problem_id": pid, "language": "python", "source": "print(1)", "stdin": ""}
    assert c.post("/api/test", json=test).status_code == 401
    page = c.get("/").text
    assert "利用停止中です" in page and "迷惑行為" not in page and "ログアウト" not in page
    assert submit(c, pid, "print(2)").url.path == "/login"
    for wrong, status in (("wrong-pass", 400), ("pass1234", 403)):  # パスワードを知らない人には、停止中だと教えない
        r = TestClient(app).post("/login", data={"login": "suspended@example.com", "password": wrong})
        assert r.status_code == status and ("利用停止中です" in r.text) == (status == 403)

    # 所属・提出・順位はそのままで、同じチームの人は今までどおり使える
    with SessionLocal() as db:
        assert db.scalars(select(Submission.id).where(Submission.user_id == uid)).all() == before
    assert table() == standings
    assert mate.get(f"/contests/{cid}/submissions").status_code == 200 and "停止される人" in mate.get(f"/contests/{cid}").text

    # 解除すると、もう一度ログインして使える。停止した記録は残る。停止中でなければ削除できない
    assert f"/admin/users/{uid}/delete" in admin.get("/admin/users").text
    assert "解除しました" in admin.post(f"/admin/users/{uid}/unsuspend").text
    assert f"/admin/users/{uid}/delete" not in admin.get("/admin/users").text
    assert "利用停止中のアカウントだけ" in admin.post(f"/admin/users/{uid}/delete").text
    assert "利用停止中（" not in admin.get("/admin/users").text and "前回の停止" in admin.get(url).text
    assert _login("suspended@example.com", "pass1234") == 200
    c.post("/login", data={"login": "suspended@example.com", "password": "pass1234"})
    assert "停止チーム" in c.get(f"/contests/{cid}").text

    # 停止中なら削除でき、提出はチームに残る
    admin.post(url, data=data)
    assert "suspended@example.com を削除しました" in admin.post(f"/admin/users/{uid}/delete").text
    assert admin.get(url).status_code == 404
    with SessionLocal() as db:
        assert db.get(Submission, before[0]).user_id is None


def test_user_list_folds_teams(admin):
    c = user_client("many-teams@example.com", "たくさん参加した人")
    row = lambda: admin.get("/admin/users").text.split("many-teams@example.com</td>")[1].split("</td>")[0]  # noqa: E731
    assert "なし" in row()
    for i in range(3):
        create_team(c, new_contest(admin, f"折りたたみ {i}"), f"チーム {i} 組")
        assert ("<details" in row()) == (i > 0)  # 1 つだけなら、そのまま出す
    assert "3 チーム</summary>" in row() and "チーム 2 組" in row()
    page = admin.get("/admin").text
    assert 'href="/admin/users">ユーザー管理</a>' in page and 'class="subnav"' not in page


def test_send_mail(monkeypatch, caplog):
    """設定があれば Brevo の API で送り、失敗してもサイトは止めない。"""
    requests = []

    def urlopen(request, timeout):
        requests.append(request)
        if len(requests) > 1:
            raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, io.BytesIO(b"bad key"))
        return io.BytesIO(b"{}")

    monkeypatch.setattr(mail.urllib.request, "urlopen", urlopen)
    mail._send("to@example.com", "件名", "本文")
    assert requests == [] and "本文" in caplog.text  # 設定が無ければログに出すだけ
    monkeypatch.setattr(config, "BREVO_API_KEY", "test-key")
    monkeypatch.setattr(config, "MAIL_FROM", "from@example.com")
    mail._send("to@example.com", "件名", "本文")
    body = json.loads(requests[0].data)
    assert (body["to"], body["sender"]["email"], body["subject"], body["textContent"]) == (
        [{"email": "to@example.com"}], "from@example.com", "件名", "本文")
    assert requests[0].get_header("Api-key") == "test-key"
    mail._send("to@example.com", "件名", "本文")
    assert "401" in caplog.text and "bad key" in caplog.text


def _editor_template(page: str, lang="cpp") -> str:
    """提出フォームで、その言語のエディタに最初から入るコード。"""
    return html.unescape(re.search(rf'<option value="{lang}"[^>]*? data-template="([^"]*)"', page)[1])


def test_code_templates(admin):
    cid = new_contest(admin, "ひな形のコンテスト")
    pid = new_problem(admin, cid, "A", "ひな形の問題")
    configure(cid)
    c, other = (user_client(f"template-{n}@example.com", f"ひな形 {n}") for n in ("a", "b"))
    for client, team in [(c, "ひな形を変えるチーム"), (other, "ひな形を変えないチーム")]:
        create_team(client, cid, team)
    pages = [f"/contests/{cid}/submit", f"/problems/{pid}"]
    default, python = LANGUAGES["cpp"].template, LANGUAGES["python"].template
    macro = '\n#define rep(i, n) for (int i = 0; i < (n); i++)\n#define S "a&b"\n\nint main() {\n\trep(i, 3) {}\n}\n'
    save = lambda **codes: c.post("/account/templates", data={"language": [*codes], "source": [*codes.values()]})  # noqa: E731

    assert [_editor_template(c.get(url).text) for url in pages] == [default] * 2
    # ブラウザは改行を CRLF で送る。変えていない言語は、もとのひな形のままにする
    page = save(cpp=macro.replace("\n", "\r\n"), python=python.replace("\n", "\r\n"), unknown="x").text
    assert "ひな形を保存しました" in page and "data-unsaved" not in page
    assert re.search(r'<option value="cpp"[^>]* data-syntax="1"', page) and "code_editor.js" in page  # 設定の画面でも構文チェックが動く
    assert ">\n" + html.escape(macro).replace("&#x27;", "&#39;").replace("&quot;", "&#34;") + "</textarea>" in page  # 先頭の改行も残る
    assert [_editor_template(c.get(url).text) for url in pages] == [macro] * 2
    assert _editor_template(c.get(pages[0]).text, "python") == python
    assert _editor_template(other.get(pages[0]).text) == default  # ほかの人には影響しない
    with SessionLocal() as db:
        assert db.scalars(select(User).where(User.name == "ひな形 a", User.email.like("template-%"))).one().code_templates == {"cpp": macro}

    # 大きすぎるときは保存せず、入力した内容は画面に残す
    r = save(cpp="// 長い\n" + "x" * config.MAX_SOURCE_BYTES, python="print(1)")
    assert r.status_code == 400 and "ひな形が大きすぎます" in r.text and "data-unsaved" in r.text and "// 長い" in r.text and "print(1)</textarea>" in r.text
    assert _editor_template(c.get(pages[0]).text) == macro

    save(cpp="")  # 何も書かれていない状態から始めることもできる
    assert _editor_template(c.get(pages[0]).text) == ""
    save(cpp=default)  # 最初の状態に戻す
    assert _editor_template(c.get(pages[0]).text) == default
    with SessionLocal() as db:
        assert db.scalars(select(User).where(User.email == "template-a@example.com")).one().code_templates == {}
    assert TestClient(app).post("/account/templates", follow_redirects=False).headers["location"] == "/login"


def test_names_do_not_break_confirmation(admin):
    """名前に ' が入っていても、必ず確認が出る。"""
    cid = new_contest(admin, "確認のコンテスト")
    with SessionLocal() as db:
        db.get(Contest, cid).name = "It's a contest"
        db.commit()
    c = user_client("quote@example.com", "O'Brien")
    c.post(f"/contests/{cid}/team/create", data={"team_name": "Let's AC"})
    page = admin.get(f"/admin/contests/{cid}/teams").text
    assert "O&#39;Brien" in page and "Let&#39;s AC" in page
    settings = admin.get(f"/admin/contests/{cid}").text
    assert 'data-confirm="コンテスト「It&#39;s a contest」' in settings
    for html in (page, settings):
        assert set(re.findall(r'onsubmit="([^"]*)"', html)) == {"return confirm(this.dataset.confirm)"}

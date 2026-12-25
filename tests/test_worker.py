"""提出 1 件の処理の流れのテスト: 判定が決まったらすぐ保存し、残りのケースは手が空いたときに全て実行する。"""
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.db import SessionLocal
from app.judge import worker as judge
from app.judge.sandbox import Workspace
from app.judge.scheduler import cpu_lock
from app.main import app
from app.models import AC, IE, RE, WA, WJ, Contest, Problem, Submission, Team, Testcase

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("python3") is None or shutil.which("g++") is None,
    reason="Linux と g++ が必要",
)

# 入力の数だけ動きが変わる提出: 0 なら不正解、負なら異常終了、大きい数なら CPU をその分（ミリ秒）使う
SOURCE = """
import time
n = int(input())
while time.process_time() * 1000 < n:
    pass
print("x" if n == 0 else 1 // (n > 0))
"""


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        c.post("/admin/login", data={"password": "admin-pass"})
        yield c


@pytest.fixture(autouse=True)
def no_other_submissions(client):
    """ほかのテストの提出が残っていると、順番待ちの結果が変わる。"""
    with SessionLocal() as db:
        db.execute(delete(Contest))
        db.commit()
    judge.worker.arrived.clear()
    judge.worker.stopping.clear()


def new_submission(numbers, problem_id=None, source=SOURCE, **problem) -> tuple[int, int]:
    """numbers を入力に持つ問題（と、その提出）を作り、(提出の id, 問題の id) を返す。"""
    with SessionLocal() as db:
        if problem_id is None:
            contest = Contest(name="c", visible=True, teams=[Team(name="t", join_code=f"code{time.time_ns() % 10**10}")])
            contest.problems.append(Problem(label="A", title="t", time_limit_ms=5000, testcases=[
                Testcase(name=str(i), input_data=b"%d\n" % n, output_data=b"1\n") for i, n in enumerate(numbers, 1)
            ], **problem))
            db.add(contest)
            db.flush()
            problem_id = contest.problems[0].id
        team_id = db.get(Problem, problem_id).contest.teams[0].id
        sub = Submission(team_id=team_id, problem_id=problem_id, language="python", source=source)
        db.add(sub)
        db.commit()
        return sub.id, problem_id


def state(sid) -> tuple[str, list[str], int]:
    """(判定, ケースごとの結果, 残りのケース数)"""
    with SessionLocal() as db:
        sub = db.get(Submission, sid)
        assert [r.testcase_name for r in sub.results] == sorted(r.testcase_name for r in sub.results)
        return sub.status, [r.status for r in sub.results], sub.cases_left


def test_verdict_is_saved_before_running_the_rest(monkeypatch):
    sid, _ = new_submission([1, 0, -1, 1])
    seen = []
    monkeypatch.setattr(judge, "_has_waiting", lambda: seen.append(state(sid)) or False)
    judge.judge_submission(sid)
    assert seen[0] == (WA, [AC, WA], 2)  # 判定が決まった時点で保存されている
    assert state(sid) == (WA, [AC, WA, RE, AC], 0)  # その後、残りも全て実行される


def test_accepted_submission_runs_all_cases_at_once(monkeypatch):
    sid, _ = new_submission([1, 1, 1])
    monkeypatch.setattr(judge, "_run_rest", lambda *_: pytest.fail("残りは無いはず"))
    judge.judge_submission(sid)
    assert state(sid) == (AC, [AC, AC, AC], 0)


def test_new_submission_is_judged_before_the_rest():
    first, pid = new_submission([0, 1, -1])
    second, _ = new_submission([], pid, "print(1)")
    assert judge.claim_next() == first
    judge.judge_submission(first)
    assert state(first) == (WA, [WA], 2)  # 判定だけして、待っている提出に順番を譲る
    assert judge.claim_next() == second
    judge.judge_submission(second)
    assert state(second) == (AC, [AC, AC, AC], 0)
    assert judge.claim_next() is None and judge.next_unfinished() == first
    judge.finish_submission(first)
    assert state(first) == (WA, [WA, AC, RE], 0)  # 続きから実行し、判定は変わらない
    assert judge.next_unfinished() is None


def test_running_case_gives_way_to_a_code_test():
    sid, _ = new_submission([0, 2500])
    with ThreadPoolExecutor(1) as pool:
        judging = pool.submit(judge.judge_submission, sid)
        while state(sid)[0] != WA:
            time.sleep(0.01)
        time.sleep(0.2)  # 2.5 秒かかるケースを実行し始めるのを待つ
        started = time.monotonic()
        with cpu_lock.low(timeout=10) as acquired:
            assert acquired and time.monotonic() - started < 2
        judging.result()
    assert state(sid) == (WA, [WA, AC], 0)  # 中断したケースは最初からやり直している
    with SessionLocal() as db:
        assert db.get(Submission, sid).time_ms >= 2500


def test_paused_submission_cannot_be_read_by_others(monkeypatch):
    """順番を譲っている間に動くほかの提出が、途中の提出の作業フォルダ（ソースコードがある）を読めないこと。"""
    sid, _ = new_submission([0, 1])
    modes = []

    class Recorded(Workspace):
        def __init__(self):
            super().__init__()
            monkeypatch.setattr(judge, "_has_waiting", lambda: modes.append(self.root.stat().st_mode & 0o777) or False)

    monkeypatch.setattr(judge, "Workspace", Recorded)
    judge.judge_submission(sid)
    assert modes == [0o700] and state(sid) == (WA, [WA, AC], 0)


@pytest.mark.parametrize("change", ["rejudge", "delete"])
def test_rest_is_dropped_when_submission_changes(monkeypatch, change):
    sid, _ = new_submission([0, 1, 1])

    def change_submission():
        with SessionLocal() as db:
            sub = db.get(Submission, sid)
            if change == "delete":
                db.delete(sub)
            else:  # 管理画面のリジャッジと同じ
                sub.results.clear()
                sub.status, sub.cases_left = WJ, 0
            db.commit()
        return False

    monkeypatch.setattr(judge, "_has_waiting", change_submission)
    judge.judge_submission(sid)
    if change == "rejudge":
        assert state(sid) == (WJ, [], 0)
    else:
        with SessionLocal() as db:
            assert db.get(Submission, sid) is None


def test_deleted_cases_are_skipped(monkeypatch):
    """残りのケースが途中で削除されたら、判定はそのままで、今あるケースだけを後で実行する。"""
    sid, pid = new_submission([0, 1, 1])

    def delete_case():
        with SessionLocal() as db:
            db.execute(delete(Testcase).where(Testcase.problem_id == pid, Testcase.name == "2"))
            db.commit()
        return False

    monkeypatch.setattr(judge, "_has_waiting", delete_case)
    judge.judge_submission(sid)
    assert state(sid) == (WA, [WA], 2)
    assert judge.run_next() and state(sid) == (WA, [WA, AC], 0)
    assert not judge.run_next()


def test_solution_is_checked_between_verdicts_and_the_rest():
    """優先する順: 提出の判定 → AC チェック → 判定が決まった提出の残りのケース。"""
    sid, pid = new_submission([0, 1])
    with SessionLocal() as db:
        problem = db.get(Problem, pid)
        problem.solution_language, problem.solution_source, problem.solution_status = "python", "print(1)", WJ
        db.commit()

    def progress():
        with SessionLocal() as db:
            return state(sid), db.get(Problem, pid).solution_status

    assert judge.run_next() and progress() == ((WA, [WA], 1), WJ)
    assert judge.run_next() and progress() == ((WA, [WA], 1), AC)
    assert judge.run_next() and progress() == ((WA, [WA, AC], 0), AC)
    assert not judge.run_next()


# 入力が 2 のケースでだけ異常終了する判定プログラム
BROKEN_CHECKER = """
#include <cstdio>
int main(int argc, char* argv[]) {
    int n; fscanf(fopen(argv[1], "r"), "%d", &n);
    char out[8] = ""; fscanf(fopen(argv[2], "r"), "%7s", out);
    return n == 2 ? 3 : out[0] == '1' ? 0 : 1;
}
"""


@pytest.mark.parametrize("numbers,expected", [
    ([1, 2, 0], (IE, [AC, IE, WA], 0)),
    ([1, 0, 2, 1], (WA, [AC, WA, IE, AC], 0)),  # 判定が決まった後なら、判定は変わらない
])
def test_broken_checker_is_internal_error(numbers, expected):
    sid, _ = new_submission(numbers, judge_mode="special", checker_source=BROKEN_CHECKER)
    judge.judge_submission(sid)
    assert state(sid) == expected
    with SessionLocal() as db:
        assert ("運営" in db.get(Submission, sid).compile_message) == (expected[0] == IE)


def test_worker_finishes_everything():
    slow, pid = new_submission([0, 2500])
    judge.worker.start()
    try:
        while state(slow)[0] != WA:
            time.sleep(0.01)
        second, _ = new_submission([], pid, "print(1)")
        judge.worker.wake()
        while state(second)[0] != AC:
            time.sleep(0.01)
        assert state(slow) == (WA, [WA], 1)  # 残りのケースの実行を中断して、新しい提出を先に判定する
        while state(slow)[2]:
            time.sleep(0.01)
        assert state(slow) == (WA, [WA, AC], 0)
    finally:
        judge.worker.stop()
        judge.worker._thread.join()
        judge.worker._thread = None


def test_submission_page_shows_progress(client):
    sid, _ = new_submission([1, 0, -1, 1])
    assert 'http-equiv="refresh"' in client.get(f"/submissions/{sid}").text  # ジャッジ待ち
    judge.judge_submission(sid)
    page = client.get(f"/submissions/{sid}").text
    assert 'http-equiv="refresh"' not in page and "残り" not in page
    assert page.count("× 2") == 1 and page.count("× 1") == 2  # AC 2 件、WA と RE が 1 件ずつ
    with SessionLocal() as db:
        db.get(Submission, sid).cases_left = 3
        db.commit()
    page = client.get(f"/submissions/{sid}").text
    assert 'http-equiv="refresh"' in page and "残り 3 ケース" in page
    client.post(f"/admin/submissions/{sid}/rejudge")
    assert state(sid) == (WJ, [], 0)

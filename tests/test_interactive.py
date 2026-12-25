"""インタラクティブ問題のテスト。判定プログラムと提出プログラムを実際に対話させる（Linux と g++ がある環境のみ）。"""
import shutil
import sys

import pytest
from sqlalchemy import select

from app import config
from app.db import SessionLocal
from app.judge.checker import INTERACTIVE, CheckerError, JudgeSpec
from app.judge.codetest import run_tests
from app.judge.languages import LANGUAGES
from app.judge.worker import check_solution, judge_source, judge_submission, worker
from app.models import AC, JUDGING, WA, Problem, Submission
from test_app import admin, case, create_team, new_contest, new_problem, submit, user_client  # noqa: F401

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("g++") is None or shutil.which("python3") is None,
    reason="Linux と g++ が必要",
)

# 数当て: 入力ファイルの数 X（1〜1000）を、10 回以内の質問で当てる。
#   ? n → X < n なら "<"、そうでなければ ">="     ! n → 解答
INTERACTOR = r"""
#include <cstdio>
int main(int argc, char* argv[]) {
    int secret; if (fscanf(fopen(argv[1], "r"), "%d", &secret) != 1) return 3;
    char op; int n;
    for (int turn = 0; ; turn++) {
        if (scanf(" %c %d", &op, &n) != 2) { fprintf(stderr, "no answer"); return 2; }
        if (op == '!') { fprintf(stderr, n == secret ? "found" : "wrong number"); return n == secret ? 0 : 1; }
        if (turn == 10) { fprintf(stderr, "too many queries"); return 1; }
        puts(secret < n ? "<" : ">="); fflush(stdout);
    }
}
"""
SPEC = JudgeSpec(INTERACTIVE, checker_source=INTERACTOR)
CASES = [("1", b"1\n", b""), ("2", b"777\n", b""), ("3", b"1000\n", b"")]

SOLVE = """
#include <iostream>
int main() {
    int lo = 1, hi = 1001;
    while (hi - lo > 1) {
        int mid = (lo + hi) / 2; std::string s;
        std::cout << "? " << mid << std::endl;
        std::cin >> s;
        (s == "<" ? hi : lo) = mid;
    }
    std::cout << "! " << lo << std::endl;
}
"""
SOLVE_PY = """
lo, hi = 1, 1001
while hi - lo > 1:
    mid = (lo + hi) // 2
    print("?", mid, flush=True)
    if input() == "<": hi = mid
    else: lo = mid
print("!", lo, flush=True)
"""


def statuses(source, cases=CASES, language="cpp", spec=SPEC, tl=10000):
    outcome = judge_source(LANGUAGES[language], source, tl, 256, cases, spec)
    assert outcome.status != "CE", outcome.compile_message
    return [c.status for c in outcome.cases]


@pytest.mark.parametrize("language,source", [("cpp", SOLVE), ("python", SOLVE_PY)])
def test_correct_dialogue(language, source):
    assert statuses(source, language=language) == ["AC", "AC", "AC"]


@pytest.mark.parametrize("source,expected", [
    ("print('! 777')", "AC"),
    ("print('! 5')", "WA"),
    ("pass", "WA"),  # 何も答えずに終わった
    ("for i in range(1, 1000): print('?', i, flush=True); input()", "WA"),  # 質問が多すぎる
    ("print('? 5', flush=True); 1 // 0", "RE"),  # 対話の途中で異常終了した
    ("import os, signal\nprint('? 5', flush=True); os.kill(os.getpid(), signal.SIGSEGV)", "RE"),
    ("print('! 777', flush=True); 1 // 0", "RE"),  # 正解しても、正しく終了しなければ RE
    ("print('! 777', flush=True)\nfor _ in range(50000): print('x' * 100)", "AC"),  # 正解の後の余分な出力は無視する
    ("import sys\nprint('! 777', flush=True); sys.stdin.read()", "AC"),  # 判定が終わると、入力も終わる
    ("a = []\nwhile True: a.append(' ' * 10**7)", "MLE"),
])
def test_how_programs_end(source, expected):
    # どちらのプログラムが先に終わるかで結果が変わらないことを確かめるため、繰り返す
    assert statuses(source, [CASES[1]] * 3, "python") == [expected] * 3


def test_missing_flush_is_tle(monkeypatch):
    monkeypatch.setattr(config, "WALL_TIME_FACTOR", 1)  # 互いに待ち続けるので、実際の時間の上限まで待つことになる
    # Python の input() は自動で flush するが、エディタのひな形の sys.stdin.readline はしない
    source = "import sys\ninput = sys.stdin.readline\n" + SOLVE_PY.replace(", flush=True", "")
    assert statuses(source, CASES[:1], "python", tl=300) == ["TLE"]


def test_busy_loop_is_tle():
    assert statuses("print('? 5', flush=True)\nwhile True: pass", CASES[:1], "python", tl=300) == ["TLE"]


def test_broken_interactor_is_internal_error():
    crash = JudgeSpec(INTERACTIVE, checker_source="#include <cstdlib>\nint main() { abort(); }")
    assert statuses(SOLVE_PY, CASES[:1], "python", crash) == ["IE"]
    out = judge_source(LANGUAGES["python"], SOLVE_PY, 10000, 256, CASES, JudgeSpec(INTERACTIVE, checker_source="int main( {"))
    assert out.status == "IE" and "運営" in out.compile_message
    with pytest.raises(CheckerError):  # コードテストでも、対話の相手がいなければ実行しない
        run_tests(LANGUAGES["python"], SOLVE_PY, 10000, 256, CASES, crash)


def test_endless_output_is_wrong_answer(monkeypatch):
    # testlib のように、読んだ文字を全て覚えておく判定プログラム。メモリを使い切っても、原因は提出のほうにある
    monkeypatch.setattr("app.judge.interactive.INTERACTOR_MEMORY_MB", 64)
    source = "#include <iostream>\n#include <vector>\nint main() { std::vector<int> v; char c; while (std::cin.get(c)) v.push_back(c); }"
    spec = JudgeSpec(INTERACTIVE, checker_source=source)
    flood = "while True: print('\\n' * 100000)"
    assert statuses(flood, CASES[:1], "python", spec) == ["WA"]
    assert "判定: 出力が多すぎます" in run_tests(LANGUAGES["python"], flood, 10000, 256, CASES[:1], spec).results[0].dialog


def test_interactor_can_use_answer_file():
    # 出力ファイル（省略できる）は、判定プログラムの 3 番目の引数で渡される
    source = r"""
    #include <cstdio>
    int main(int argc, char* argv[]) {
        int a, b; return fscanf(fopen(argv[3], "r"), "%d", &a) == 1 && scanf("%d", &b) == 1 && a == b ? 0 : 1;
    }"""
    cases = [("1", b"\n", b"42\n"), ("2", b"\n", b"43\n")]
    assert statuses("print(42)", cases, "python", JudgeSpec(INTERACTIVE, checker_source=source)) == ["AC", "WA"]


def test_standard_streams_can_be_reopened():
    # 本番の提出プログラムは別のユーザーで動くので、パイプの持ち主でなくても /dev/stdin を開けないといけない
    source = "import os\nassert os.fstat(0).st_mode & 0o4 and os.fstat(1).st_mode & 0o2\nopen('/dev/stdout', 'w').write('! 777')"
    assert statuses(source, [CASES[1]], "python") == ["AC"]


def test_code_test_shows_the_dialogue():
    results = run_tests(LANGUAGES["python"], SOLVE_PY, 10000, 256, [CASES[1], ("自由入力", b"<\n" * 20, None)], SPEC).results
    judged, custom = results
    assert (judged.verdict, judged.expected, judged.input) == ("AC", None, "777\n")
    lines = judged.dialog.splitlines()
    assert lines[:4] == ["> ? 501", "< >=", "> ? 751", "< >="] and "> ! 777" in lines and lines[-1] == "判定: found"
    # 自由入力では判定せず、入力した内容をそのまま渡して実行する
    assert (custom.verdict, custom.dialog) == ("OK", None) and custom.output.startswith("? 501\n")


def test_long_dialogue_is_truncated():
    chatty = "for i in range(20000): print('?' if i < 3 else '  ' * 10, 5 if i < 3 else '')\nprint('! 777')"
    dialog = run_tests(LANGUAGES["python"], chatty, 10000, 256, [CASES[1]], SPEC).results[0].dialog
    assert len(dialog) < 100_000 and "...(省略)" in dialog


@pytest.mark.skipif(not config.TESTLIB_DIR, reason="TESTLIB_DIR が必要")
def test_testlib_interactor():
    source = r"""
    #include "testlib.h"
    using namespace std;
    int main(int argc, char* argv[]) {
        registerInteraction(argc, argv);
        int secret = inf.readInt();
        for (int turn = 0; turn <= 10; turn++) {
            string op = ouf.readToken("[?!]");
            int n = ouf.readInt(1, 1001);
            if (op == "!") { if (n == secret) quitf(_ok, "found"); quitf(_wa, "wrong number"); }
            cout << (secret < n ? "<" : ">=") << endl;
        }
        quitf(_wa, "too many queries");
    }"""
    spec = JudgeSpec(INTERACTIVE, checker_source=source)
    assert statuses(SOLVE, spec=spec) == ["AC", "AC", "AC"]
    assert statuses("print('! 5')", CASES[:1], "python", spec) == ["WA"]
    assert statuses("pass", CASES[:1], "python", spec) == ["WA"]
    assert statuses("while True: print('\\n' * 100000)", CASES[:1], "python", spec) == ["WA"]


# ---------- 画面 ----------

def test_interactive_problem_from_creation_to_result(admin, monkeypatch):  # noqa: F811
    # ほかのテストが残した提出や、アプリを終了した跡があっても、残りのケースを後回しにしない
    monkeypatch.setattr("app.judge.worker._has_waiting", lambda: False)
    worker.stopping.clear()
    cid = new_contest(admin, "対話するコンテスト")
    form = {"label": "A", "title": "数当て", "points": "100", "time_limit_ms": "10000", "memory_limit_mb": "256",
            "judge_mode": "interactive", "interactor_source": INTERACTOR}
    r = admin.post(f"/admin/contests/{cid}/problems/new", data={**form, "interactor_source": " "})
    assert "対話する判定プログラムを入力してください" in r.text
    r = admin.post(f"/admin/contests/{cid}/problems/new", data={**form, "interactor_source": "int main( {"})
    assert "判定プログラムのコンパイルに失敗しました" in r.text
    pid = int(str(r.url).rsplit("/", 1)[1])

    # 出力は、サンプルも含めて省略できる
    cases = {**case(1, "1", "777"), **case(2, "2", "1000"), **case(3, "sample1", "5", kind="sample")}
    r = admin.post(f"/admin/problems/{pid}", data={**form, **cases})
    assert "判定プログラムのコンパイルに成功しました" in r.text and "テストケースを 2 件追加しました" in r.text
    assert "出力が空" not in r.text

    # AC チェックで正解にならなかったら、そのケースのやりとりを作問者に見せる
    def check(source):
        solution = {"solution_language": "python", "solution_source": source, "check": "1"}
        assert "ACチェック中" in admin.post(f"/admin/problems/{pid}", data=solution).text
        with SessionLocal() as db:
            db.get(Problem, pid).solution_status = JUDGING
            db.commit()
        check_solution(pid)
        with SessionLocal() as db:
            return db.get(Problem, pid).solution_status, admin.get(f"/admin/problems/{pid}/check").text

    status, page = check("print('! 777')")
    assert status == WA and "3 件中 2 件目の「2.txt」" in page and "&gt; ! 777\n判定: wrong number" in page
    assert "登録されている出力" not in page
    status, page = check(SOLVE_PY)
    assert status == AC and "3 件すべて正解しました" in page

    user = user_client("interactive@example.com", "対話する人")
    create_team(user, cid, "対話チーム")
    page = user.get(f"/problems/{pid}").text
    assert "flush してください" in page and "ジャッジに渡される値の例 1" in page and "出力例" not in page
    r = user.post("/api/test", json={"problem_id": pid, "language": "python", "source": SOLVE_PY})
    (result,) = r.json()["results"]
    assert result["verdict"] == "AC" and "> ! 5" in result["dialog"]

    submit(user, pid, SOLVE_PY, "python")
    submit(user, pid, "print('! 777')", "python")
    with SessionLocal() as db:
        ids = db.scalars(select(Submission.id).where(Submission.problem_id == pid).order_by(Submission.id)).all()
    for sid in ids:
        judge_submission(sid)
    with SessionLocal() as db:
        assert [[r.status for r in db.get(Submission, sid).results] for sid in ids] == [["AC"] * 3, ["AC", "WA", "WA"]]

    # 判定プログラムが動かないときは、参加者に詳細を見せずに知らせる
    admin.post(f"/admin/problems/{pid}", data={**form, "interactor_source": "int main() { return 5; }"})
    r = user.post("/api/test", json={"problem_id": pid, "language": "python", "source": SOLVE_PY})
    assert r.status_code == 400 and "運営に連絡" in r.json()["message"] and "終了コード" not in r.text
    r = admin.post("/api/test", json={"problem_id": pid, "language": "python", "source": SOLVE_PY})
    assert "終了コード 5" in r.json()["message"]  # 作問者には見せる

    # ほかの判定方法では出力が要る。サンプルは出力が無いと保存できず、ほかのケースは保存して知らせる
    r = admin.post(f"/admin/problems/{pid}", data={"judge_mode": "exact"})
    assert "出力が空のサンプルがあります（sample1.txt）" in r.text
    other = new_problem(admin, cid, "B")
    assert "出力が空のテストケースがあります（1.txt）" in admin.post(f"/admin/problems/{other}", data=case(1, "1", "1")).text

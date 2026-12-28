"""実際に g++ でコンパイル・実行するテスト（Linux + g++ がある環境のみ）。"""
import dataclasses
import os
import shutil
import sys

import pytest

from app.judge.languages import LANGUAGES
from app.judge.sandbox import _reap
from app.judge.worker import judge_source

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("g++") is None, reason="Linux と g++ が必要"
)

CPP = LANGUAGES["cpp"]
CASES = [("1", b"1 2\n", b"3\n"), ("2", b"10 20\n", b"30\n")]

AC_SRC = """
#include <bits/stdc++.h>
using namespace std;
int main(){ long long a,b; cin>>a>>b; cout<<a+b<<endl; }
"""


def run(src, cases=CASES, tl=2000):
    return judge_source(CPP, src, tl, 256, cases)


def test_ac():
    out = run(AC_SRC)
    assert out.status == "AC"
    assert [c.status for c in out.cases] == ["AC", "AC"]


def test_all_cases_run_and_first_failure_decides():
    src = AC_SRC.replace("cout<<a+b<<endl;", "if(a==10) cout<<0<<endl; else if(a==5) abort(); else cout<<a+b<<endl;")
    out = run(src, CASES + [("3", b"5 5\n", b"10\n"), ("4", b"1 1\n", b"2\n")])
    assert out.status == "WA"  # 後のケースが RE でも、最初に AC 以外になったケースの結果になる
    assert [c.status for c in out.cases] == ["AC", "WA", "RE", "AC"]
    assert out.cases_left == 0


def test_ce():
    out = run("int main( { }")
    assert out.status == "CE"
    assert "error" in out.compile_message


def test_re():
    out = run("#include <cstdlib>\nint main(){ abort(); }")
    assert out.status == "RE"


def test_tle():
    out = run("int main(){ volatile unsigned long long x=0; while(true) x++; }", tl=500)
    assert out.status == "TLE"


def test_huge_allocation_is_mle():
    src = "#include <vector>\n#include <cstdio>\nint main(){ std::vector<char> v(1ull<<30, 1); printf(\"%d\", v[123]); }"
    assert run(src).status == "MLE"


def test_memory_over_limit_is_mle():
    # 制限 64MB に対して 70MB を実際に使う（仮想メモリの余裕の範囲内でも MLE になる）
    src = "#include <vector>\n#include <cstdio>\nint main(){ std::vector<char> v(70<<20, 1); long s=0; for(char c: v) s+=c; printf(\"%ld\", s>0?3L:0L); }"
    out = judge_source(CPP, src, 2000, 64, [("1", b"", b"3\n")])
    assert out.status == "MLE"
    assert out.memory_kb > 64 * 1024


def test_memory_is_measured_without_parent_overhead():
    out = run(AC_SRC)
    assert out.status == "AC"
    assert 0 < out.memory_kb < 20 * 1024  # 親(Python)のメモリが混ざらない


def test_no_env_leak():
    src = '#include <cstdio>\n#include <cstdlib>\nint main(){ const char* s=getenv("SECRET_KEY"); puts(s ? s : "none"); }'
    out = run(src, cases=[("1", b"", b"none\n")])
    assert out.status == "AC"


def test_leftover_processes_are_cleaned_up():
    # コンテナではアプリが PID 1 になり、提出が裏に残したプロセスはアプリの子になる
    pid = os.posix_spawn(sys.executable, [sys.executable, "-c", ""], {})
    _reap(os.getuid())
    with pytest.raises(ChildProcessError):  # もう片付いている
        os.waitpid(pid, 0)


def test_no_testcases_is_ie():
    assert run(AC_SRC, cases=[]).status == "IE"


def test_code_test_runs_all_samples():
    from app.judge.codetest import run_tests

    wrong_on_second = AC_SRC.replace("cout<<a+b", "cout<<(a==10?0:a+b)")
    out = run_tests(CPP, wrong_on_second, 2000, 256, CASES + [("free", b"4 5\n", None)])
    assert out.compile_ok
    assert [r.verdict for r in out.results] == ["AC", "WA", "OK"]
    assert out.results[1].output.strip() == "0" and out.results[1].expected.strip() == "30"
    assert run_tests(CPP, "int main(){", 2000, 256, CASES).compile_ok is False


def test_syntax_check_reports_missing_semicolon():
    from app.judge.codetest import syntax_check

    src = "#include <cstdio>\nint main() {\n    int x = 1\n    printf(\"%d\", x);\n}\n"
    diags = syntax_check(CPP, src)
    errors = [d for d in diags if d.severity == "error"]
    # GCC は次の行の先頭で報告するが、VS Code と同じく ; が抜けた行の末尾に線を引く
    assert errors and (errors[0].line, errors[0].column) == (3, 14) and ";" in errors[0].message
    assert syntax_check(CPP, AC_SRC) == []


def test_float_mode():
    from app.judge.checker import FLOAT, JudgeSpec

    src = "#include <cstdio>\nint main(){ double a,b; scanf(\"%lf %lf\",&a,&b); printf(\"%.10f\\n\", a/b); }"
    cases = [("1", b"1 3\n", b"0.333333333333\n")]
    assert run_with(src, cases, JudgeSpec(FLOAT, 1e-6)).status == "AC"
    assert run_with(src, cases).status == "WA"  # 完全一致だと WA


SUM_CHECKER = r'''
#include "testlib.h"
int main(int argc, char* argv[]) {
    registerTestlibCmd(argc, argv);
    long long s = inf.readLong();
    long long a = ouf.readLong(), b = ouf.readLong();
    if (a + b != s) quitf(_wa, "sum is %lld", a + b);
    quitf(_ok, "ok");
}
'''


@pytest.mark.skipif(not __import__("app.config", fromlist=["x"]).TESTLIB_DIR, reason="TESTLIB_DIR が必要")
def test_special_judge_accepts_any_valid_answer():
    from app.judge.checker import SPECIAL, JudgeSpec
    from app.judge.codetest import run_tests

    spec = JudgeSpec(SPECIAL, checker_source=SUM_CHECKER)
    cases = [("1", b"10\n", b"")]  # 和が 10 なら何でも正解（出力は登録しなくてよい）
    one_nine = "#include <cstdio>\nint main(){ puts(\"1 9\"); }"
    assert run_with(one_nine, cases, spec).status == "AC"
    assert run_with("#include <cstdio>\nint main(){ puts(\"2 9\"); }", cases, spec).status == "WA"
    # コードテストでも同じ判定を使う
    assert [r.verdict for r in run_tests(CPP, one_nine, 2000, 256, cases, spec).results] == ["AC"]
    # 判定プログラムが壊れていたら IE（詳細は参加者に見せない）
    broken = run_with(one_nine, cases, JudgeSpec(SPECIAL, checker_source="int main( {"))
    assert broken.status == "IE" and "運営" in broken.compile_message


# testlib を使わない判定プログラム。和が入力と同じなら正解で、負の数があると異常終了する（登録した出力は読まない）
PLAIN_CHECKER = r'''
#include <fstream>
#include <iostream>
int main(int argc, char* argv[]) {
    std::ifstream in(argv[1]), out(argv[2]);
    long long s, a, b;
    in >> s;
    if (!(out >> a >> b)) return 2;
    if (a < 0) return 3;
    std::cout << "sum is " << a + b;
    return a + b == s ? 0 : 1;
}
'''


# 登録した出力と同じ数なら正解にする判定プログラム。出力が登録されていなければ異常終了する
ANSWER_CHECKER = r'''
#include <fstream>
int main(int argc, char* argv[]) {
    std::ifstream out(argv[2]), answer(argv[3]);
    long long actual, expected;
    if (!(answer >> expected)) return 3;
    return out >> actual && actual == expected ? 0 : 1;
}
'''


def test_special_judge_can_read_registered_output():
    """登録した出力は、判定プログラムの 3 つ目の引数に渡す。提出・コードテスト・サンプルの確認のどれでも同じ。"""
    from app.judge.checker import SPECIAL, JudgeSpec, rejected_samples
    from app.judge.codetest import run_tests

    spec = JudgeSpec(SPECIAL, checker_source=ANSWER_CHECKER)
    src = '#include <cstdio>\nint main(){ puts("7"); }'
    cases = [("same", b"x\n", b"7\n"), ("different", b"x\n", b"8\n"), ("none", b"x\n", b"")]
    assert [run_with(src, [case], spec).status for case in cases] == ["AC", "WA", "IE"]
    assert [r.verdict for r in run_tests(CPP, src, 2000, 256, cases, spec).results] == ["AC", "WA", "IE"]
    assert rejected_samples(ANSWER_CHECKER, [("sample1", b"x\n", b"8\n")]) == []


def test_code_test_uses_special_judge():
    """サンプルの一括テストも提出と同じ判定プログラムを使う。判定できなければ、提出と同じく IE にする。"""
    from app.judge.checker import SPECIAL, JudgeSpec
    from app.judge.codetest import run_tests

    src = '#include <cstdio>\nint main(){ int s; if (scanf("%d", &s) != 1 || s == 0) return 1; puts(s < 0 ? "-1 0" : "1 9"); }'
    ac, wa, crash, re = [("ac", b"10\n", b"5 5\n"), ("wa", b"11\n", b"5 6\n"), ("crash", b"-1\n", b"0 -1\n"), ("re", b"0\n", b"0 0\n")]
    free = ("自由入力", b"10\n", None)
    spec = JudgeSpec(SPECIAL, checker_source=PLAIN_CHECKER)
    results = run_tests(CPP, src, 2000, 256, [ac, wa, crash, re, free], spec).results
    assert [r.verdict for r in results] == ["AC", "WA", "IE", "RE", "OK"]
    assert [run_with(src, [case], spec).status for case in (ac, wa, crash, re)] == ["AC", "WA", "IE", "RE"]
    broken = JudgeSpec(SPECIAL, checker_source="int main( {")
    results = run_tests(CPP, src, 2000, 256, [ac, re, free], broken).results
    assert [r.verdict for r in results] == ["IE", "RE", "OK"] and results[0].output == "1 9\n"


def test_rejected_samples():
    from app.judge.checker import CheckerError, rejected_samples

    good = ("sample1", b"10\n", b"5 5\n")
    assert rejected_samples(PLAIN_CHECKER, []) == rejected_samples(PLAIN_CHECKER, [good]) == []
    assert rejected_samples(PLAIN_CHECKER, [good, ("sample2", b"10\n", b"5 6\n")]) == [("sample2", "sum is 11")]
    with pytest.raises(CheckerError, match="サンプル sample3 を判定できませんでした"):
        rejected_samples(PLAIN_CHECKER, [("sample3", b"10\n", b"-1 11\n"), good])
    with pytest.raises(CheckerError, match="コンパイルに失敗"):
        rejected_samples("int main( {", [good])


@pytest.fixture
def db(tmp_path, monkeypatch):
    """ワーカーが使う DB を、このテスト専用の空の DB にする。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db import Base

    engine = create_engine(f"sqlite:///{tmp_path}/worker.db")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)
    monkeypatch.setattr("app.judge.worker.SessionLocal", session)
    with session() as db:
        yield db


def test_solution_check(db, monkeypatch):
    """模範解答を全ケースで判定して、結果を問題に記録する。提出があれば提出を先に判定する。"""
    from app.judge import worker
    from app.models import AC, CE, IE, JUDGING, WA, WJ, Contest, Problem, Submission, Team, Testcase

    contest = Contest(name="c")
    problem = Problem(contest=contest, label="A", title="p", solution_source=AC_SRC, solution_status=WJ)
    problem.testcases = [
        Testcase(name="2", input_data=b"10 20\n", output_data=b"30\n"),
        Testcase(name="10", input_data=b"3 4\n", output_data=b"7\n"),
    ]
    submission = Submission(problem=problem, team=Team(contest=contest, name="t", join_code="x"), language="cpp", source=AC_SRC)
    db.add(submission)
    db.commit()

    def check(**changes):
        for name, value in changes.items():
            setattr(problem, name, value)
        problem.solution_status = WJ
        db.commit()
        assert worker.run_next()
        db.refresh(problem)
        return problem.solution_status, problem.solution_result

    assert worker.run_next()
    db.refresh(submission)
    db.refresh(problem)
    assert (submission.status, problem.solution_status) == (AC, WJ)
    status, result = check()
    assert (status, result["total"]) == (AC, 2) and "failed" not in result
    assert not worker.run_next()  # 待っているものは無い

    status, result = check(solution_source='#include <cstdio>\nint main(){ puts("30"); }')
    assert status == WA and result["failed"] == {
        "name": "10.txt", "number": 2, "input": "3 4\n", "output": "30\n", "expected": "7\n"}
    status, result = check(solution_source="int main( {")
    assert status == CE and "error" in result["message"] and "failed" not in result
    assert check(solution_language="cobol")[0] == IE
    # 判定プログラムの不具合は、参加者には見せないが、作問者には詳細を見せる
    status, result = check(solution_language="cpp", solution_source=AC_SRC, judge_mode="special", checker_source="int main( {")
    assert status == IE and "コンパイルに失敗" in result["message"]
    status, result = check(checker_source="int main(){ return 9; }")
    assert status == IE and "ケース 2.txt" in result["message"]

    # 特別ジャッジでは、サンプルの出力例が正解になるかも確かめる。ほかのケースの出力は登録しなくてよい
    problem.testcases.append(Testcase(name="sample1", input_data=b"10\n", output_data=b"5 6\n", is_sample=True))
    problem.testcases[0].output_data = b""
    status, result = check(checker_source=PLAIN_CHECKER, solution_source='#include <cstdio>\nint main(){ int s; scanf("%d", &s); printf("0 %d", s); }')
    assert (status, result["rejected_samples"]) == (WA, [["sample1.txt", "sum is 11"]]) and "failed" not in result
    problem.testcases[-1].output_data = b"5 5\n"
    status, result = check()
    assert (status, result["total"], result["samples"], result["rejected_samples"]) == (AC, 3, 1, [])
    status, result = check(solution_source='#include <cstdio>\nint main(){ puts("1 9"); }')  # 10 のときだけ正解
    assert status == WA and result["failed"] == {
        "name": "10.txt", "number": 2, "input": "3 4\n", "output": "1 9\n", "expected": "7\n", "message": "sum is 10"}
    status, result = check(solution_source='#include <cstdio>\nint main(){ puts("1 1"); }')
    assert status == WA and result["failed"] == {  # 登録していない出力は表示しない
        "name": "2.txt", "number": 1, "input": "10 20\n", "output": "1 1\n", "message": "sum is 2"}
    problem.testcases[-1].output_data = b"-1 11\n"  # 判定プログラムが異常終了する
    status, result = check()
    assert status == IE and "サンプル sample1.txt を判定できませんでした" in result["message"]
    check(judge_mode="exact")

    # チェック中に問題が変わったら（保存すると JUDGING ではなくなる）、その結果は使わない
    def save_while_judging(*args, **kwargs):
        problem.solution_status = ""
        db.commit()
        yield worker.JudgeOutcome(status=AC)

    with monkeypatch.context() as m:
        m.setattr(worker, "judge_steps", save_while_judging)
        assert check()[0] == ""
    # 途中でサーバーが止まったら、起動したときにやり直す
    problem.solution_status = JUDGING
    db.commit()
    worker.reset_stuck()
    db.refresh(problem)
    assert problem.solution_status == WJ


def test_cases_are_read_while_judging(db, monkeypatch):
    """ケースは実行する直前に 1 件ずつ読み込む。判定中に削除されたら、残ったケースで最初から判定し直す。"""
    from sqlalchemy import delete
    from sqlalchemy.exc import OperationalError

    from app.judge import sandbox, worker
    from app.models import AC, IE, WJ, Contest, Problem, Submission, Team, Testcase

    contest = Contest(name="c")
    problem = Problem(contest=contest, label="A", title="p")
    problem.testcases = [
        Testcase(name=name, input_data=b"3 4\n", output_data=b"7\n", is_sample=name == "2") for name in ("10", "2", "1")
    ]
    submission = Submission(problem=problem, team=Team(contest=contest, name="t", join_code="x"), language="cpp", source=AC_SRC)
    db.add(submission)
    db.commit()

    samples = worker.StoredCases(db, problem.id, samples_only=True)
    assert len(samples) == 1 and list(samples) == [("2.txt", b"3 4\n", b"7\n")]

    def judge():
        assert worker.run_next()
        db.refresh(submission)
        return submission.status, [r.testcase_name for r in submission.results]

    execute = sandbox.execute

    def delete_last_case(*args, **kwargs):
        db.execute(delete(Testcase).where(Testcase.name == "10"))
        db.commit()
        return execute(*args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(sandbox, "execute", delete_last_case)
        assert judge() == (WJ, [])
    assert judge() == (AC, ["1.txt", "2.txt"])

    # 途中で DB から読み込めなくなったら IE にする。詳細は参加者に見せない
    def fail(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("connection lost"))

    submission.status = WJ
    db.commit()
    with monkeypatch.context() as m:
        m.setattr(sandbox, "execute", fail)
        assert judge()[0] == IE
    assert submission.compile_message == ""


def run_with(src, cases, spec=None):
    from app.judge.checker import JudgeSpec

    return judge_source(CPP, src, 2000, 256, cases, spec or JudgeSpec())


# ---------- C++ 以外の言語（処理系が入っている環境でだけ実行する） ----------

def _lang(key):
    if key not in LANGUAGES:
        pytest.skip(f"{key} の処理系が無い")
    return LANGUAGES[key]


@pytest.mark.parametrize("key,ac,ce", [
    ("c", '#include <stdio.h>\nint main(void){long long a,b;scanf("%lld %lld",&a,&b);printf("%lld\\n",a+b);}', "int main( {"),
    ("python", "a, b = map(int, input().split())\nprint(a + b)\n", "def f(:\n    pass\n"),
    ("pypy", "a, b = map(int, input().split())\nprint(a + b)\n", "def f(:\n    pass\n"),
    ("javascript", 'const [a,b]=require("fs").readFileSync(0,"utf8").trim().split(/\\s+/).map(Number);\nconsole.log(a+b);\n', "let x = ;\n"),
    ("java", "import java.util.*;\npublic class Main{public static void main(String[] x){Scanner s=new Scanner(System.in);System.out.println(s.nextLong()+s.nextLong());}}", "public class Main {"),
    ("rust", "use std::io::*;\nfn main(){let mut s=String::new();stdin().read_to_string(&mut s).unwrap();let v:Vec<i64>=s.split_whitespace().map(|x|x.parse().unwrap()).collect();println!(\"{}\",v[0]+v[1]);}", "fn main( {"),
    ("go", "package main\nimport \"fmt\"\nfunc main(){var a,b int\nfmt.Scan(&a,&b)\nfmt.Println(a+b)}", "package main\nfunc main( {"),
])
def test_other_languages(key, ac, ce):
    lang = _lang(key)
    assert judge_source(lang, ac, 5000, 256, CASES).status == "AC"
    assert judge_source(lang, ce, 5000, 256, CASES).status == "CE"


@pytest.mark.parametrize("key,src", [
    ("python", "a = [0] * (10**8)\nprint(len(a))\n"),
    ("javascript", "const a=[];while(true){a.push(new Array(1e6).fill(1));}\n"),
])
def test_other_languages_mle(key, src):
    assert judge_source(_lang(key), src, 5000, 256, CASES).status == "MLE"


@pytest.mark.parametrize("key,src", [
    ("python", "a = bytearray(600 << 20)\nprint(3)\n"),
    ("javascript", "const a = new Int32Array(1.5e8);\na.fill(1);\nconsole.log(3);\n"),  # ヒープの上限には数えられない
])
def test_program_is_stopped_at_memory_limit(key, src):
    """rlimit をかけない言語でも、制限を超えたらすぐ止める（600MB まで使わせると、サーバーごと落ちる）。"""
    lang = dataclasses.replace(_lang(key), memory_mode="heap")
    out = judge_source(lang, src, 5000, 128, CASES)
    assert out.status == "MLE"
    assert 128 * 1024 < out.memory_kb < 400 * 1024


def test_python_and_javascript_deep_recursion():
    py = "import sys\nsys.setrecursionlimit(10**6)\ndef f(n): return 0 if n == 0 else f(n-1) + 1\nprint(f(100000) * 0 + 3)\n"
    assert judge_source(_lang("python"), py, 5000, 256, CASES[:1]).status == "AC"
    js = "function f(n){return n===0?0:f(n-1)+1}\nconsole.log(f(100000)*0+3)\n"
    assert judge_source(_lang("javascript"), js, 5000, 256, CASES[:1]).status == "AC"


def test_python_syntax_check():
    from app.judge.codetest import syntax_check

    diags = syntax_check(_lang("python"), "x = 1\nif x = 2:\n    pass\n")
    assert diags and diags[0].line == 2 and diags[0].severity == "error"
    assert syntax_check(_lang("python"), "print(1)\n") == []


def test_code_test_shows_why_it_failed():
    """コードテストでは、標準エラー出力と実行時エラーの理由を見せる。"""
    from app.judge.codetest import run_tests

    def result(key, src):
        return run_tests(LANGUAGES[key], src, 5000, 256, [("free", b"", None)]).results[0]

    r = result("python", "a = [1, 2]\nprint('before')\nprint(a[5])\n")
    assert (r.verdict, r.output, r.reason) == ("RE", "before\n", "")
    assert 'File "main.py", line 3' in r.stderr and "IndexError: list index out of range" in r.stderr

    main = "#include <bits/stdc++.h>\nusing namespace std;\nint main(){ %s }"
    r = result("cpp", main % 'cerr << "debug" << endl; cout << 1 << endl;')
    assert (r.verdict, r.stderr, r.reason) == ("OK", "debug\n", "")
    assert "メモリアクセス" in result("cpp", main % "int* volatile p = nullptr; *p = 1;").reason
    assert "0 での割り算" in result("cpp", main % "volatile int a = 0; cout << 10 / a;").reason
    r = result("cpp", main % "vector<int> v(3); v.at(5);")
    assert "異常終了" in r.reason and "out_of_range" in r.stderr
    assert "終了コード 3" in result("cpp", main % "return 3;").reason
    r = result("cpp", main % "for (int i = 0; i < 9999; i++) cerr << i << endl;")
    assert r.stderr.startswith("(省略)...\n") and r.stderr.endswith("9998\n") and len(r.stderr) < 5000

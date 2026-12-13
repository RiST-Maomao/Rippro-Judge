"""実際に g++ でコンパイル・実行するテスト（Linux + g++ がある環境のみ）。"""
import shutil
import sys

import pytest

from app.judge.languages import LANGUAGES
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


def test_wa_stops_early():
    out = run('#include <cstdio>\nint main(){ puts("3"); }')
    assert out.status == "WA"
    assert [c.status for c in out.cases] == ["AC", "WA"]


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


def test_no_testcases_is_ie():
    assert run(AC_SRC, cases=[]).status == "IE"


def test_code_test_runs_all_samples():
    from app.judge.codetest import run_tests

    wrong_on_second = AC_SRC.replace("cout<<a+b", "cout<<(a==10?0:a+b)")
    out = run_tests(CPP, wrong_on_second, 2000, 256, CASES + [("free", b"4 5\n", None)])
    assert out.compile_ok
    # ジャッジと違い途中で止めず全ケース実行する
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
    cases = [("1", b"10\n", b"5 5\n")]  # 想定解は 5 5 だが、和が 10 なら何でも正解
    one_nine = "#include <cstdio>\nint main(){ puts(\"1 9\"); }"
    assert run_with(one_nine, cases, spec).status == "AC"
    assert run_with("#include <cstdio>\nint main(){ puts(\"2 9\"); }", cases, spec).status == "WA"
    # コードテストでも同じ判定を使う
    assert [r.verdict for r in run_tests(CPP, one_nine, 2000, 256, cases, spec).results] == ["AC"]
    # 判定プログラムが壊れていたら IE（詳細は参加者に見せない）
    broken = run_with(one_nine, cases, JudgeSpec(SPECIAL, checker_source="int main( {"))
    assert broken.status == "IE" and "運営" in broken.compile_message


def run_with(src, cases, spec=None):
    from app.judge.checker import JudgeSpec

    return judge_source(CPP, src, 2000, 256, cases, spec or JudgeSpec())

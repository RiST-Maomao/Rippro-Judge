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

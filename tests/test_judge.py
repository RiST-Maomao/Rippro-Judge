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


def test_memory_limit_is_re():
    src = "#include <vector>\n#include <cstdio>\nint main(){ std::vector<char> v(1ull<<30, 1); printf(\"%d\", v[123]); }"
    out = run(src)
    assert out.status == "RE"


def test_no_env_leak():
    src = '#include <cstdio>\n#include <cstdlib>\nint main(){ const char* s=getenv("SECRET_KEY"); puts(s ? s : "none"); }'
    out = run(src, cases=[("1", b"", b"none\n")])
    assert out.status == "AC"


def test_no_testcases_is_ie():
    assert run(AC_SRC, cases=[]).status == "IE"

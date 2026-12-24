"""提出言語の定義。言語を増やすときはここに追加する。

処理系（コンパイラ・インタプリタ）がインストールされていない言語は自動的に一覧から外れる。
Docker イメージには全ての言語を入れてある（Dockerfile 参照）。
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field

from .. import config

# 仮想メモリ上限に足す余裕（libstdc++ や Python 本体の読み込み分）
AS_SLACK_MB = 32
# データ上限で制限する言語の余裕（ランタイムの管理領域など）
DATA_SLACK_MB = 128


@dataclass(frozen=True)
class Language:
    key: str
    label: str
    source_name: str
    compile_cmd: tuple[str, ...]  # 空ならコンパイルなし
    run_cmd: tuple[str, ...]  # "{memory_mb}" はメモリ制限(MB)に置き換えられる
    # エディタの赤波線用。文法だけを調べるコマンド（空なら構文チェックなし）
    syntax_check_cmd: tuple[str, ...] = ()
    diagnostic_format: str = "gcc"  # gcc（ファイル:行:列: error: ...）/ node
    monaco: str = "cpp"  # エディタの色分けの種類
    template: str = ""  # エディタの初期コード
    env: dict[str, str] = field(default_factory=dict)
    # メモリの制限方法
    #   as   … 仮想メモリ上限(RLIMIT_AS)。C / C++ / Python / Rust
    #   data … 書き込み可能メモリの上限(RLIMIT_DATA)。起動時に大きな仮想メモリを予約する PyPy / Go
    #   heap … rlimit は掛けず、処理系のヒープ上限（-Xmx など）と実測の最大メモリで判定する。Java / Node.js
    #          （スレッドのスタックがデータ上限に数えられ、起動できなくなるため）
    memory_mode: str = "as"
    nproc: int = 64  # プロセス・スレッド数の上限
    tool: str = ""  # この実行ファイルが無ければ言語を無効にする

    def run_args(self, memory_mb: int) -> list[str]:
        return [a.replace("{memory_mb}", str(memory_mb)) for a in self.run_cmd]

    def run_limits(self, memory_mb: int) -> dict:
        common = {"env": self.env, "nproc": self.nproc}
        if self.memory_mode == "data":
            return {"memory_mb": None, "data_mb": memory_mb + DATA_SLACK_MB, **common}
        if self.memory_mode == "heap":
            return {"memory_mb": None, "stack_mb": memory_mb, **common}
        return {"memory_mb": memory_mb + AS_SLACK_MB, **common}


def _versions() -> dict[str, str]:
    """Docker イメージのビルド時に記録した処理系のバージョン（ラベルに使う）。"""
    path = os.environ.get("LANG_VERSIONS_FILE", "/opt/lang-versions.json")
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# Python の構文チェック: コンパイルして SyntaxError を gcc と同じ形式で出力する
_PY_SYNTAX = (
    "import sys\n"
    "src = open(sys.argv[1], encoding='utf-8', errors='replace').read()\n"
    "try:\n"
    "    compile(src, 'main.py', 'exec')\n"
    "except SyntaxError as e:\n"
    "    print(f'main.py:{e.lineno or 1}:{e.offset or 1}: error: {e.msg}')\n"
)

_TEMPLATES = {
    "cpp": "#include <bits/stdc++.h>\nusing namespace std;\n\nint main() {\n    \n}\n",
    "c": "#include <stdio.h>\n\nint main(void) {\n    \n    return 0;\n}\n",
    "python": "import sys\ninput = sys.stdin.readline\n\n",
    "java": (
        "import java.util.*;\n\n"
        "public class Main {\n"
        "    public static void main(String[] args) {\n"
        "        Scanner sc = new Scanner(System.in);\n"
        "        \n"
        "    }\n"
        "}\n"
    ),
    "rust": (
        "use std::io::{self, Read};\n\n"
        "fn main() {\n"
        "    let mut s = String::new();\n"
        "    io::stdin().read_to_string(&mut s).unwrap();\n"
        "    let mut it = s.split_whitespace();\n"
        "    \n"
        "}\n"
    ),
    "go": (
        "package main\n\n"
        "import (\n\t\"bufio\"\n\t\"fmt\"\n\t\"os\"\n)\n\n"
        "func main() {\n"
        "\tr := bufio.NewReader(os.Stdin)\n"
        "\tw := bufio.NewWriter(os.Stdout)\n"
        "\tdefer w.Flush()\n\n"
        "\tvar n int\n"
        "\tfmt.Fscan(r, &n)\n"
        "\tfmt.Fprintln(w, n)\n"
        "}\n"
    ),
    "javascript": 'const input = require("fs").readFileSync(0, "utf8");\nconst lines = input.split("\\n");\n\n',
}


def _label(versions: dict[str, str], key: str, with_version: str, without: str) -> str:
    v = versions.get(key)
    return with_version.format(v=v) if v else without


def _all_languages() -> list[Language]:
    v = _versions()
    pch = ("-I", config.PCH_INCLUDE_DIR) if config.PCH_INCLUDE_DIR else ()
    gcc_diag = ("-fsyntax-only", "-fdiagnostics-plain-output", "-fmax-errors=20")
    go_env = {
        "GO111MODULE": "off", "GOPROXY": "off", "GOTOOLCHAIN": "local", "CGO_ENABLED": "0",
        "GOFLAGS": "-trimpath", "GOMAXPROCS": "1",
    }
    return [
        Language(
            key="cpp", label=config.CPP_LABEL, source_name="main.cpp", tool=config.CXX,
            compile_cmd=(config.CXX, *config.CXX_FLAGS, *pch, "-o", "main", "main.cpp"),
            run_cmd=("./main",),
            syntax_check_cmd=(config.CXX, *config.CXX_FLAGS, *pch, *gcc_diag, "main.cpp"),
            monaco="cpp", template=_TEMPLATES["cpp"],
        ),
        Language(
            key="c", label=_label(v, "c", "C (GCC {v})", "C (GCC)"), source_name="main.c", tool=config.CC,
            compile_cmd=(config.CC, "-std=gnu17", "-O2", "-DONLINE_JUDGE", "-o", "main", "main.c", "-lm"),
            run_cmd=("./main",),
            syntax_check_cmd=(config.CC, "-std=gnu17", "-DONLINE_JUDGE", *gcc_diag, "main.c"),
            monaco="c", template=_TEMPLATES["c"],
        ),
        Language(
            key="python", label=_label(v, "python", "Python (CPython {v})", "Python"), source_name="main.py", tool="python3",
            # 文法エラーをコンパイルエラー(CE)として扱う
            compile_cmd=("python3", "-m", "py_compile", "main.py"),
            run_cmd=("python3", "main.py"),
            syntax_check_cmd=("python3", "-c", _PY_SYNTAX, "main.py"),
            monaco="python", template=_TEMPLATES["python"],
            env={"PYTHONDONTWRITEBYTECODE": "1"},
        ),
        Language(
            key="pypy", label=_label(v, "pypy", "Python (PyPy {v})", "Python (PyPy)"), source_name="main.py", tool="pypy3",
            compile_cmd=("pypy3", "-m", "py_compile", "main.py"),
            run_cmd=("pypy3", "main.py"),
            syntax_check_cmd=("pypy3", "-c", _PY_SYNTAX, "main.py"),
            monaco="python", template=_TEMPLATES["python"],
            memory_mode="data",
        ),
        Language(
            key="java", label=_label(v, "java", "Java (OpenJDK {v})", "Java"), source_name="Main.java", tool="javac",
            compile_cmd=(
                "javac", "-J-Xmx512m", "-J-XX:+UseSerialGC", "-J-XX:-UsePerfData",
                "-encoding", "UTF-8", "Main.java",
            ),
            run_cmd=(
                "java", "-Xmx{memory_mb}m", "-Xss64m", "-XX:+UseSerialGC", "-XX:ActiveProcessorCount=1",
                "-XX:-UsePerfData", "Main",
            ),
            monaco="java", template=_TEMPLATES["java"],
            memory_mode="heap", nproc=128,
        ),
        Language(
            key="rust", label=_label(v, "rust", "Rust (rustc {v})", "Rust"), source_name="main.rs", tool="rustc",
            compile_cmd=("rustc", "--edition", "2021", "-O", "-o", "main", "main.rs"),
            run_cmd=("./main",),
            monaco="rust", template=_TEMPLATES["rust"],
        ),
        Language(
            key="go", label=_label(v, "go", "Go ({v})", "Go"), source_name="main.go", tool="go",
            # 標準ライブラリのビルド結果をイメージ作成時に /opt/gocache に用意してある。
            # 提出ごとに作業ディレクトリへ複製して使う（共有すると他の提出から書き換えられるため）。
            compile_cmd=(
                "sh", "-c",
                'cp -r /opt/gocache .gocache 2>/dev/null; '
                'GOCACHE="$PWD/.gocache" GOPATH="$PWD/.gopath" exec go build -o main main.go',
            ),
            run_cmd=("./main",),
            syntax_check_cmd=("gofmt", "-e", "-l", "main.go"),
            monaco="go", template=_TEMPLATES["go"], env=go_env,
            memory_mode="data",
        ),
        Language(
            key="javascript", label=_label(v, "javascript", "JavaScript (Node.js {v})", "JavaScript (Node.js)"), source_name="main.js",
            tool="node",
            compile_cmd=("node", "--check", "main.js"),
            run_cmd=("node", "--max-old-space-size={memory_mb}", "--stack-size=65500", "main.js"),
            syntax_check_cmd=("node", "--check", "main.js"),
            diagnostic_format="node",
            monaco="javascript", template=_TEMPLATES["javascript"],
            memory_mode="heap",
        ),
    ]


def _available(lang: Language) -> bool:
    if lang.key == "cpp":
        return True  # ジャッジの基本言語（無ければ CE になるだけ）
    if config.ENABLED_LANGUAGES and lang.key not in config.ENABLED_LANGUAGES:
        return False
    return bool(lang.tool) and shutil.which(lang.tool) is not None


LANGUAGES: dict[str, Language] = {lang.key: lang for lang in _all_languages() if _available(lang)}
DEFAULT_LANGUAGE = "cpp"


def python_language() -> Language:
    """テストケースの生成に使う Python（提出できる言語に Python を含めていなくても使う）。"""
    return next(lang for lang in _all_languages() if lang.key == "python")

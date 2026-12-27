"""コードテスト（サンプル一括実行・自由入力での実行）と、エディタ用の構文チェック。

どちらも提出にはならず、順位表にも影響しない。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .checker import INTERACTIVE, CheckerError, Judge, JudgeSpec
from .languages import Language
from .sandbox import STDERR_TAIL_BYTES, Workspace, compile_in, execute

OUTPUT_DISPLAY_LIMIT = 16 * 1024
SYNTAX_CHECK_TIMEOUT_SEC = 15


@dataclass
class TestCaseResult:
    name: str
    input: str
    expected: str | None  # 自由入力のときは None
    output: str
    verdict: str  # AC / WA / RE / TLE / MLE / IE（判定できない）。自由入力で正常終了したら OK
    time_ms: int
    memory_kb: int
    dialog: str | None = None  # インタラクティブ問題のやりとり（このとき expected は None）
    stderr: str = ""  # 標準エラー出力（長ければ末尾だけ）
    reason: str = ""  # RE の理由


@dataclass
class TestOutcome:
    compile_ok: bool
    compile_message: str = ""
    results: list[TestCaseResult] = field(default_factory=list)


def display_text(data: bytes) -> str:
    """画面に出すための文字列。長ければ途中で切る。"""
    s = data[:OUTPUT_DISPLAY_LIMIT].decode("utf-8", errors="replace")
    return s + ("\n...(省略)" if len(data) > OUTPUT_DISPLAY_LIMIT else "")


def _stderr_text(data: bytes, ws: Workspace) -> str:
    """標準エラー出力。エラーの位置が読みやすいよう、作業フォルダのパスは消して「main.py」だけにする。"""
    s = data.decode("utf-8", errors="replace").replace(f"{ws.build}/", "")
    return ("(省略)...\n" if len(data) == STDERR_TAIL_BYTES else "") + s


def _verdict(judge: Judge | None, ws: Workspace, input_data: bytes, output: bytes, expected: bytes) -> str:
    if judge is None:
        return "IE"
    try:
        ok, _ = judge.accepts(ws, input_data, output, expected)
    except CheckerError:
        return "IE"
    return "AC" if ok else "WA"


def run_tests(
    lang: Language,
    source: str,
    time_limit_ms: int,
    memory_limit_mb: int,
    cases: list[tuple[str, bytes, bytes | None]],
    spec: JudgeSpec = JudgeSpec(),
) -> TestOutcome:
    """全ケースを実行して出力と判定を返す。

    判定プログラムに問題があるときは出力だけ見せる。インタラクティブ問題は対話の相手がいないと実行できないので、
    CheckerError を送出する。
    """
    interactive = spec.mode == INTERACTIVE
    judge = None
    if any(expected is not None for _, _, expected in cases):
        try:
            judge = Judge(spec)
        except CheckerError:
            if interactive:
                raise
            # 判定できないケースは IE にして出力だけ見せる
    with Workspace() as ws:
        ws.write_source(lang.source_name, source)
        message = ""
        if lang.compile_cmd:
            ok, message = compile_in(ws, lang.compile_cmd, env=lang.env)
            if not ok:
                return TestOutcome(compile_ok=False, compile_message=message)
        outcome = TestOutcome(compile_ok=True, compile_message=message)
        for name, input_data, expected in cases:
            if interactive and expected is not None:
                res = judge.run(ws, lang, input_data, expected, time_limit_ms, memory_limit_mb, record=True)
                verdict = res.status
            else:
                res = execute(ws, lang, input_data, time_limit_ms, memory_limit_mb)
                verdict = res.status
                if verdict == "OK" and expected is not None:
                    verdict = _verdict(judge, ws, input_data, res.output, expected)
            outcome.results.append(TestCaseResult(
                name=name,
                input=display_text(input_data),
                expected=display_text(expected) if expected is not None and not interactive else None,
                output=display_text(res.output),
                verdict=verdict,
                time_ms=res.time_ms,
                memory_kb=res.memory_kb,
                dialog=res.dialog,
                stderr=_stderr_text(res.stderr, ws),
                reason=res.reason,
            ))
        return outcome


# gcc / Python / gofmt 形式:  main.cpp:3:14: error: ...   （gofmt は「error:」が無い）
_DIAG_RE = re.compile(
    r"^(?:\./)?(?P<file>[\w.]+):(?P<line>\d+)(?::(?P<col>\d+))?: "
    r"(?:(?P<sev>fatal error|error|warning|note)(?:\[\w+\])?: )?(?P<msg>.*)$"
)
# node --check 形式:  /path/main.js:3   …   SyntaxError: Unexpected token
_NODE_LOC_RE = re.compile(r"main\.js:(\d+)$")


@dataclass
class Diagnostic:
    line: int
    column: int
    severity: str  # error / warning / note
    message: str


def syntax_check(lang: Language, source: str) -> list[Diagnostic]:
    """コンパイラの構文チェックを実行し、エラー・警告の位置を返す。"""
    if not lang.syntax_check_cmd:
        return []
    with Workspace() as ws:
        ws.write_source(lang.source_name, source)
        _, message = compile_in(
            ws, lang.syntax_check_cmd, timeout_sec=SYNTAX_CHECK_TIMEOUT_SEC, env=lang.env
        )
    if lang.diagnostic_format == "node":
        return _parse_node(message)
    lines = source.split("\n")
    diagnostics = []
    for line in message.splitlines():
        m = _DIAG_RE.match(line)
        if not m or m.group("file") != lang.source_name:
            continue
        sev = m.group("sev") or "error"
        severity = "error" if "error" in sev else sev
        d = Diagnostic(int(m.group("line")), int(m.group("col") or 1), severity, m.group("msg"))
        diagnostics.append(_move_to_previous_token(d, lines))
    return diagnostics


def _parse_node(message: str) -> list[Diagnostic]:
    line_no = None
    for line in message.splitlines():
        if line_no is None and (m := _NODE_LOC_RE.search(line)):
            line_no = int(m.group(1))
        elif line_no is not None and re.match(r"^\w*Error: ", line):
            return [Diagnostic(line_no, 1, "error", line)]
    return []


def _move_to_previous_token(d: Diagnostic, lines: list[str]) -> Diagnostic:
    """「expected ';' before 'printf'」は次の行の先頭で報告されるので、
    VS Code と同じく抜けている行（直前の空でない行）の末尾に位置を移す。"""
    if not (d.message.startswith("expected ") and " before " in d.message):
        return d
    if not (1 <= d.line <= len(lines)):
        return d
    current = lines[d.line - 1]
    if current[: d.column - 1].strip():  # 同じ行の途中なら移さない
        return d
    for no in range(d.line - 1, 0, -1):
        prev = lines[no - 1].rstrip()
        if prev.strip():
            return Diagnostic(no, len(prev) + 1, d.severity, d.message)
    return d

"""テストケースの自動生成のテスト。"""
import io
import random
import shutil
import sys
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db import SessionLocal
from app.judge import gen_runner, generate
from app.judge.scheduler import cpu_lock
from app.main import app
from app.models import AC, Problem, Submission, Team, Testcase
from test_app import admin, case, new_contest, new_problem  # noqa: F401
from test_interactive import INTERACTOR, SOLVE_PY

needs_linux = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("g++") is None or shutil.which("python3") is None,
    reason="Linux と g++ が必要",
)

ALL_CASES = [(kind, no) for kind, k in generate.KINDS.items() for no in range(1, k.count + 1)]


# ---------- 入力を作る関数 ----------

@pytest.fixture
def helpers(monkeypatch):
    """種類と番号を指定して、作問者が使う関数を呼べるようにする。"""
    def use(kind, no=1):
        monkeypatch.setattr(gen_runner, "kind", kind)
        monkeypatch.setattr(gen_runner, "no", no)
        random.seed(f"{kind}_{no}")
        return gen_runner
    return use


def edges_form_tree(n, edges) -> bool:
    parent = list(range(n + 1))

    def root(v):
        while parent[v] != v:
            v = parent[v]
        return v

    for u, v in edges:
        if root(u) == root(v):
            return False
        parent[root(u)] = root(v)
    return len(edges) == n - 1


@pytest.mark.parametrize("kind,no", ALL_CASES)
def test_values_always_satisfy_the_constraints(helpers, kind, no):
    g = helpers(kind, no)
    for lo, hi in [(1, 50), (-20, -10), (-10**9, 10**9), (7, 7)]:
        assert lo <= g.size(lo, hi) <= hi and lo <= g.num(lo, hi) <= hi
        assert all(lo <= x <= hi for x in g.nums(30, lo, hi)) and len(g.nums(30, lo, hi)) == 30
    for n, lo, hi in [(8, 1, 8), (11, -5, 5), (50, -10**9, 10**9), (0, 1, 1)]:
        a = g.nums(n, lo, hi, distinct=True)
        assert len(a) == len(set(a)) == n and all(lo <= x <= hi for x in a)
    for n in (1, 2, 3, 7, 30):
        assert sorted(g.perm(n)) == list(range(1, n + 1))
        assert edges_form_tree(n, g.tree(n))
        assert len(g.string(n, "xyz")) == n and set(g.string(n, "xyz")) <= set("xyz")
        most = n * (n - 1) // 2
        for m in {n - 1, (n - 1 + most) // 2, most}:
            edges = g.graph(n, m)
            assert len({frozenset(e) for e in edges}) == m and all(u != v and 1 <= min(u, v) and max(u, v) <= n for u, v in edges)
            assert len(g.graph(n, m // 2, connected=False)) == m // 2
    assert [len(row) for row in g.grid(3, 5)] == [5, 5, 5]


def test_each_kind_has_its_character(helpers):
    g = helpers("min")
    assert (g.size(2, 100), g.nums(3, -5, 5), g.perm(3), g.string(3)) == (2, [-5, -5, -5], [1, 2, 3], "aaa")
    g = helpers("max")
    assert (g.size(2, 100), g.nums(3, -5, 5), g.perm(3), g.string(3)) == (100, [5, 5, 5], [3, 2, 1], "zzz")
    g = helpers("small")
    assert all(2 <= g.size(2, 10**5) <= 11 and abs(g.num(-10**9, 10**9)) <= 10 and g.num(5, 10**9) <= 15 for _ in range(100))
    g = helpers("large")
    assert g.size(2, 100) == 100 and len(set(g.nums(100, 1, 10**9))) > 90
    # エッジケースは、番号の順に違う偏り方をする
    few_max, many_min, ends, ascending, descending, same = (
        (g.size(2, 100), g.nums(50, 1, 10**9)) for g in (helpers("edge", no) for no in range(1, 7))
    )
    assert few_max == (2, [10**9] * 50) and many_min == (100, [1] * 50)
    assert ends[0] == 100 and set(ends[1]) <= {1, 2, 10**9 - 1, 10**9} and len(set(ends[1])) > 1
    assert ascending[1] == sorted(ascending[1]) and descending[1] == sorted(descending[1], reverse=True)
    assert len(set(ascending[1])) > 1 and len(set(same[1])) == 1


def test_impossible_requests_are_explained(helpers):
    g = helpers("random")
    for call in (
        lambda: g.size(5, 1), lambda: g.num(5, 1), lambda: g.nums(3, 1, 2, distinct=True), lambda: g.string(3, ""),
        lambda: g.graph(4, 2), lambda: g.graph(4, 7),
    ):
        with pytest.raises(ValueError):
            call()


@pytest.mark.parametrize("name", generate.TEMPLATES)
def test_templates_work_for_every_kind(name, monkeypatch, tmp_path, capsys):
    code = generate.TEMPLATES[name].replace("00000", "00").replace("1000)", "20)")  # 小さくして速く終わらせる
    (tmp_path / "generator.py").write_text(code, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(gen_runner, "kind", "random")  # main() が書き換えるので、終わったら戻す
    monkeypatch.setattr(gen_runner, "no", 1)
    outputs = {}
    for kind, no in ALL_CASES * 2:
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{kind} {no}\n"))
        gen_runner.main()
        out = capsys.readouterr().out
        assert out.endswith("\n") and outputs.setdefault((kind, no), out) == out  # 何度作っても同じ入力になる
    assert len(set(outputs.values())) >= 10


# ---------- 生成から登録まで ----------

SUM_GENERATOR = "n = size(1, 1000)\nprint(n)\nprint(*nums(n, 1, 100))\n"
SUM_SOLUTION = "input()\nprint(sum(map(int, input().split())))"
COUNTS = {"min": 1, "small": 2, "random": 1, "edge": 2, "max": 1, "large": 1}


@pytest.fixture
def pid(admin, monkeypatch):  # noqa: F811
    monkeypatch.setattr(generate, "MAX_PAUSE_SEC", 0)  # 待ち時間を省いて速く終わらせる
    cid = new_contest(admin, f"生成のコンテスト{time.time_ns()}")
    return new_problem(admin, cid, "A", "総和", time_limit_ms="10000")


def post(admin, pid, action="generate", counts=COUNTS, **data):  # noqa: F811
    """生成のページのボタンを押し、終わるまで待って、結果のページを返す。"""
    form = {"generator_source": SUM_GENERATOR, "solution_source": SUM_SOLUTION, "solution_language": "python",
            "action": action, **{f"count_{k}": str(n) for k, n in counts.items()}, **data}
    page = admin.post(f"/admin/problems/{pid}/generate", data=form).text
    while (job := generate.latest_job(pid)) and job.running:
        time.sleep(0.02)
    return admin.get(f"/admin/problems/{pid}/generate").text if job else page


def cases_of(pid) -> dict[str, tuple[bytes, bytes, bool]]:
    with SessionLocal() as db:
        rows = db.scalars(select(Testcase).where(Testcase.problem_id == pid).order_by(Testcase.name))
        return {c.name: (c.input_data, c.output_data, c.generated) for c in rows}


def set_checked(pid) -> None:
    with SessionLocal() as db:
        db.get(Problem, pid).solution_status = AC
        db.commit()


def is_checked(pid) -> bool:
    with SessionLocal() as db:
        return db.get(Problem, pid).solution_status == AC


@needs_linux
def test_generate_and_replace(admin, pid):  # noqa: F811
    page = post(admin, pid, "trial")
    assert "試しに作った結果" in page and ">1\n1\n</pre>" in page and cases_of(pid) == {}

    page = post(admin, pid)
    assert "8 件を登録しました" in page and "入れ替えました" not in page
    cases = cases_of(pid)
    assert list(cases) == [
        "01_min_01", "02_small_01", "02_small_02", "03_random_01", "04_edge_01", "04_edge_02", "05_max_01", "06_large_01",
    ]
    assert cases["01_min_01"] == (b"1\n1\n", b"1\n", True) and cases["05_max_01"][1] == b"100000\n"
    for data, out, _ in cases.values():
        assert int(out) == sum(map(int, data.split()[1:]))
    assert "生成</span>" in admin.get(f"/admin/problems/{pid}").text

    # 手で追加・変更したケースとサンプルにしたケースは残り、残りの生成したケースだけが入れ替わる
    with SessionLocal() as db:
        ids = dict(db.execute(select(Testcase.name, Testcase.id).where(Testcase.problem_id == pid)).tuples().all())
    changed = f"case-{ids['05_max_01']}"
    admin.post(f"/admin/problems/{pid}", data={
        **case(1, "hand", "1\n5", "5"), f"{changed}-input": "1\n7", f"{changed}-output": "7", "make_sample": ids["02_small_01"],
    })
    set_checked(pid)
    page = post(admin, pid, counts={"min": 0, "small": 1, "random": 0, "edge": 0, "max": 1, "large": 0})
    assert "2 件を登録しました" in page and "前に生成した 6 件と入れ替えました" in page
    assert "「保存してACチェック」を押してください" in page and not is_checked(pid)  # ケースが変わったので、AC チェックは外れる
    after = cases_of(pid)
    assert {name: c[2] for name, c in after.items()} == {
        "02_small_01": False, "02_small_02": True, "05_max_01": False, "05_max_02": True, "hand": False,
    }
    assert after["02_small_01"][0] == cases["02_small_01"][0] and after["05_max_01"][0] == b"1\n7\n"

    # もう提出があるときだけ、リジャッジを案内する
    assert "リジャッジしてください" not in page
    with SessionLocal() as db:
        team = Team(contest_id=db.get(Problem, pid).contest_id, name="提出済みのチーム", join_code="GENERATE")
        db.add(Submission(team=team, problem_id=pid, language="cpp", source="", status="AC"))
        db.commit()
    assert "リジャッジしてください" in admin.get(f"/admin/problems/{pid}/generate").text


@needs_linux
def test_trial_keeps_the_ac_check_unless_the_solution_changes(admin, pid):  # noqa: F811
    post(admin, pid)
    set_checked(pid)
    post(admin, pid, "trial")
    assert is_checked(pid)
    post(admin, pid, "trial", solution_source=SUM_SOLUTION + "  # 変えた")
    assert not is_checked(pid)


@needs_linux
def test_empty_output_counts_as_registered(admin, pid):  # noqa: F811
    """何も出力しないのが正しいケースを、「出力がまだ登録されていない」ケースと区別する。"""
    post(admin, pid, counts={"min": 1}, solution_source="pass")
    assert [c[1] for c in cases_of(pid).values()] == [b"\n"]
    assert "出力が空" not in admin.post(f"/admin/problems/{pid}", data={"points": "200"}).text


@needs_linux
def test_same_inputs_are_registered_once(admin, pid):  # noqa: F811
    page = post(admin, pid, generator_source="print(num(1, 2))", solution_source="print(input())")
    assert "2 件を登録しました" in page and "同じ入力になった 6 件は省きました" in page
    assert sorted(c[0] for c in cases_of(pid).values()) == [b"1\n", b"2\n"]


@needs_linux
@pytest.mark.parametrize("data,messages", [
    ({"generator_source": "n = size(1, 5)\nprint(nums(n, 9, 1))"}, ["2 行目", "範囲が逆です"]),
    ({"generator_source": "print('a'"}, ["1 行目", "SyntaxError"]),
    ({"generator_source": "pass"}, ["何も出力しませんでした"]),
    ({"generator_source": "while True: pass"}, ["「最小」の 1 個目", "TLE"]),
    ({"solution_source": "int main( {", "solution_language": "cpp"}, ["模範解答のコンパイルに失敗しました", "error"]),
    ({"solution_source": "print(1 // (int(input()) - 1))"}, ["模範解答が、「最小」の 1 個目で失敗しました", "ZeroDivisionError"]),
])
def test_failures_are_explained_and_nothing_changes(admin, pid, monkeypatch, data, messages):  # noqa: F811
    monkeypatch.setattr(generate, "GENERATOR_TIME_LIMIT_MS", 1000)
    admin.post(f"/admin/problems/{pid}", data=case(1, "sample1", "1\n1", "1", kind="sample"))
    before = cases_of(pid)
    assert list(before) == ["sample1"]
    page = post(admin, pid, **data).replace("&#39;", "'")
    for message in [*messages, "何も登録していません"]:
        assert message in page
    assert cases_of(pid) == before
    with SessionLocal() as db:  # 書いたコードは保存されている
        problem = db.get(Problem, pid)
        assert all(getattr(problem, k) == v for k, v in data.items())


@needs_linux
def test_generate_with_a_checker(admin, pid):  # noqa: F811
    """特別ジャッジの問題では、判定プログラムが模範解答を正解にするかも確かめる（登録する出力も渡す）。"""
    def use_checker(limit):
        source = "#include <fstream>\nint main(int, char** v) { int x, y; std::ifstream(v[2]) >> x; std::ifstream(v[3]) >> y; return x != y || x > " + str(limit) + "; }"
        with SessionLocal() as db:
            problem = db.get(Problem, pid)
            problem.judge_mode, problem.checker_source = "special", source
            db.commit()

    use_checker(10**6)
    assert "8 件を登録しました" in post(admin, pid)
    use_checker(1)
    assert "判定プログラムが、「小さいランダム」の 1 個目で模範解答を不正解にしました" in post(admin, pid)


@needs_linux
def test_generate_for_an_interactive_problem(admin, pid):  # noqa: F811
    with SessionLocal() as db:
        problem = db.get(Problem, pid)
        problem.judge_mode, problem.interactor_source = "interactive", INTERACTOR
        db.commit()
    secret = {"generator_source": "print(num(1, 1000))"}
    counts = {"min": 1, "small": 1, "random": 2, "edge": 0, "max": 1, "large": 0}
    assert "5 件を登録しました" in post(admin, pid, counts=counts, **secret, solution_source="")
    assert {c[1] for c in cases_of(pid).values()} == {b""}
    assert "5 件を登録しました" in post(admin, pid, counts=counts, **secret, solution_source=SOLVE_PY)
    page = post(admin, pid, counts=counts, **secret, solution_source="print('! 1')")
    assert "模範解答を不正解にしました" in page and len(cases_of(pid)) == 5


def test_only_admins_can_generate(pid):
    guest, url = TestClient(app), f"/admin/problems/{pid}/generate"
    data = {"generator_source": SUM_GENERATOR, "solution_source": SUM_SOLUTION, "count_min": "1"}
    for response in (guest.get(url), guest.post(url, data=data), guest.post(f"{url}/cancel")):
        assert response.url.path == "/admin/login"
    assert generate.latest_job(pid) is None
    with SessionLocal() as db:
        assert db.get(Problem, pid).generator_source == ""


def test_form_errors(admin, pid, monkeypatch):  # noqa: F811
    monkeypatch.setattr(generate, "start", lambda *_, **__: False)
    assert "入力を作るコードを書いてください" in post(admin, pid, generator_source=" ")
    assert "1 種類につき 0〜20 件" in post(admin, pid, count_min="21")
    assert "1 件以上" in post(admin, pid, counts=dict.fromkeys(COUNTS, 0))
    assert "模範解答を入力してください" in post(admin, pid, solution_source="")
    assert "コードが大きすぎます" in post(admin, pid, generator_source="#" * 70000)
    assert "ほかのテストケースを生成しています" in post(admin, pid)


@needs_linux
def test_cancel(admin, pid):  # noqa: F811
    with cpu_lock.high():  # 生成が最初のケースで待っている間に「中止」を押す
        admin.post(f"/admin/problems/{pid}/generate", data={
            "generator_source": SUM_GENERATOR, "solution_source": SUM_SOLUTION, "solution_language": "python",
            "action": "generate", "count_small": "5"})
        assert ">中止</button>" in admin.get(f"/admin/problems/{pid}/generate").text
        assert "中止しています…" in admin.post(f"/admin/problems/{pid}/generate/cancel").text
    job = generate.latest_job(pid)
    while job.running:
        time.sleep(0.02)
    page = admin.get(f"/admin/problems/{pid}/generate").text
    assert "中止しました。" in page and "何も登録していません" in page and cases_of(pid) == {} and len(job.cases) <= 1


@needs_linux
def test_generation_leaves_room_for_syntax_checks(admin, pid, monkeypatch):  # noqa: F811
    """構文チェックは混雑していると待たずに諦めるので、生成の合間に休みを入れる。"""
    pauses = []
    monkeypatch.setattr(generate, "MAX_PAUSE_SEC", 0.01)
    monkeypatch.setattr(generate.time, "sleep", lambda sec, sleep=time.sleep: (pauses.append((sec, cpu_lock._busy)), sleep(sec)))
    post(admin, pid, "trial")
    assert pauses.count((0.01, False)) == 4  # 2 ケース × （入力を作る・模範解答を実行する）


@needs_linux
def test_generation_gives_way_to_other_work(admin, pid):  # noqa: F811
    slow = "import time\nwhile time.process_time() < 2: pass\nprint(1)"
    counts = {"min": 1, "small": 0, "random": 0, "edge": 0, "max": 0, "large": 0}
    assert generate.latest_job(pid) is None
    with SessionLocal() as db:
        problem = db.get(Problem, pid)
        problem.generator_source, problem.solution_source, problem.solution_language = slow, "print(1)", "python"
        db.commit()
    assert generate.start(pid, counts)
    assert not generate.start(pid, counts)  # 同時に生成するのは 1 つまで
    time.sleep(0.5)
    started = time.monotonic()
    with cpu_lock.low(timeout=10) as acquired:
        assert acquired and time.monotonic() - started < 1.5
    job = generate.latest_job(pid)
    assert "生成しています…" in admin.get(f"/admin/problems/{pid}/generate").text
    while job.running:
        time.sleep(0.02)
    assert not job.error and list(cases_of(pid)) == ["01_min_01"]

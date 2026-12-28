"""アクセスが集中したときのテスト: 1 件が DB を待ってもサイト全体は止まらず、一斉にログインされてもメモリを使いすぎないこと。"""
import hashlib
import importlib
import inspect
import pkgutil
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select

from app import routes
from app.auth import verify_password
from app.db import SessionLocal, engine
from app.main import app
from app.models import ProblemAsset, Testcase
from test_app import PNG_1PX, case, create_team, new_contest, new_problem, submit

# 「pass1234」で登録したときに DB に入る値。計算のしかたが変わると、登録済みの人がログインできなくなる
STORED_PASSWORD = (
    "scrypt$000102030405060708090a0b0c0d0e0f$"
    "0b3f5a87708082e200af9da878f62511ccf57cf49f109e8ff01f04ea9e8e367a"
    "bdc69c125237592993d4a7949375f86c39e0e6c3749ee748969d068deb201ea1"
)


@pytest.fixture(scope="module")
def site():
    """(管理者と参加者を兼ねるクライアント, 問題の id)。with で開くと、本番と同じく全アクセスを 1 つのイベントループで受ける。"""
    with TestClient(app) as client:
        client.post("/admin/login", data={"password": "admin-pass"})
        client.post("/register", data={"agree": "1", "email": "load@example.com", "name": "負荷", "password": "pass1234"})
        cid = new_contest(client, "混雑するコンテスト")
        create_team(client, cid, "混雑チーム")
        yield client, new_problem(client, cid, "A")


def send(client, pid, kind, name="1"):
    """提出か、テストケース・画像の追加を 1 件送る。"""
    if kind == "submit":
        return submit(client, pid)
    content = {"data": case(1, name, "1", "1")} if kind == "case" else {"files": [("images", (f"{name}.png", PNG_1PX, "image/png"))]}
    return client.post(f"/admin/problems/{pid}", headers={"Accept": "application/json"}, **content)


def test_every_route_is_a_plain_function():
    """async def のルートで DB を待つと、その間サイト全体が止まる。ルートは全て def で書く。"""
    modules = [importlib.import_module(f"app.routes.{m.name}") for m in pkgutil.iter_modules(routes.__path__)]
    endpoints = {f"{m.__name__}.{r.endpoint.__name__}": r.endpoint for m in modules for r in m.router.routes}
    assert "app.routes.public.submit" in endpoints
    assert [name for name, f in endpoints.items() if inspect.iscoroutinefunction(f)] == []


@pytest.mark.parametrize("kind", ["submit", "case", "image"])
def test_site_responds_while_a_request_waits_for_db(site, kind):
    client, pid = site
    waiting, release, timed_out = threading.Event(), threading.Event(), []

    def busy_db(*_):  # 接続が全て使用中のときのように、DB につなぐところで待たせる
        waiting.set()
        if not release.wait(5):
            timed_out.append(kind)

    event.listen(engine, "checkout", busy_db)
    try:
        with ThreadPoolExecutor(1) as pool:
            sending = pool.submit(send, client, pid, kind)
            assert waiting.wait(5)
            assert client.get("/healthz").status_code == 200  # 待っている間も、ほかのアクセスには応答する
            release.set()
            assert sending.result().status_code == 200
    finally:
        release.set()
        event.remove(engine, "checkout", busy_db)
    assert not timed_out


@pytest.mark.parametrize("kind,model,statuses", [
    ("case", Testcase, [200, 400]),  # 後のほうは、テスト名が重複していると知らせる
    ("image", ProblemAsset, [200, 200]),  # 同じ名前の画像は差し替える
])
def test_saving_twice_at_once_does_not_fail(site, kind, model, statuses):
    """同じ名前の登録が同時に重なっても、サーバーエラーにならず、1 件だけ登録される。"""
    client, pid = site
    both = threading.Barrier(2)

    def before_save(*_):  # 2 件とも保存の直前まで進むのを待つ（1 件ずつ処理されていれば、もう 1 件は来ない）
        try:
            both.wait(0.5)
        except threading.BrokenBarrierError:
            pass

    event.listen(SessionLocal, "before_flush", before_save)
    try:
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda _: send(client, pid, kind, "twice"), range(2)))
    finally:
        event.remove(SessionLocal, "before_flush", before_save)
    assert sorted(r.status_code for r in responses) == statuses
    with SessionLocal() as db:
        saved = select(func.count()).select_from(model).where(model.problem_id == pid, model.name.like("twice%"))
        assert db.scalar(saved) == 1


def test_pages_do_not_load_hidden_test_cases(site):
    """サンプル以外のケースは大きいことがある。画面を開くたびに中身を読み込むと、人数分のメモリが要る。"""
    client, _ = site
    pid = new_problem(
        client, new_contest(client, "大きいケースのコンテスト"), "A",
        **case(1, "sample1", "sample-in", "sample-out", kind="sample"), **case(2, "big", "9" * 54321, "8" * 43210),
    )
    with SessionLocal() as db:
        big = db.scalars(select(Testcase.id).where(Testcase.problem_id == pid, Testcase.name == "big")).one()
    loaded = []

    def record(target, *_):
        if "input_data" in target.__dict__:
            loaded.append(target.name)

    for when in ("load", "refresh"):  # 最初に読み込んだときと、後から中身を読み込んだとき
        event.listen(Testcase, when, record)
    try:
        page = client.get(f"/problems/{pid}").text
        assert "sample-in" in page and "sample-out" in page and "99999" not in page
        page = client.get(f"/admin/problems/{pid}").text
        assert 'data-input-size="54322" data-output-size="43211"' in page and "sample-in" in page and "99999" not in page
        client.get(f"/admin/problems/{pid}/generate")
        client.post(f"/admin/problems/{pid}", data={f"case-{big}-input": "1", f"case-{big}-output": "2"})
    finally:
        for when in ("load", "refresh"):
            event.remove(Testcase, when, record)
    assert set(loaded) == {"sample1"}
    assert 'data-input-size="2" data-output-size="2"' in client.get(f"/admin/problems/{pid}").text


def test_passwords_are_checked_on_few_threads(monkeypatch):
    """1 回の計算に約 16 MB を使い、計算したスレッドがそれを抱え続けるので、少ないスレッドだけで行う。"""
    threads, scrypt = set(), hashlib.scrypt

    def recorded(*args, **kwargs):
        threads.add(threading.get_ident())
        return scrypt(*args, **kwargs)

    monkeypatch.setattr(hashlib, "scrypt", recorded)
    with ThreadPoolExecutor(20) as pool:  # 20 人が同時にログインする
        assert all(pool.map(lambda _: verify_password("pass1234", STORED_PASSWORD), range(20)))
    assert not verify_password("pass12345", STORED_PASSWORD)
    assert len(threads) <= 2

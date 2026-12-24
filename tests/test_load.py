"""アクセスが集中したときのテスト: 1 件が DB を待ってもサイト全体は止まらず、一斉にログインされてもメモリを使いすぎないこと。"""
import hashlib
import importlib
import inspect
import pkgutil
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from app import routes
from app.auth import verify_password
from app.db import SessionLocal, engine
from app.main import app
from app.models import Testcase
from test_app import PNG_1PX, create_team, new_contest, new_problem, submit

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
        client.post("/register", data={"email": "load@example.com", "name": "負荷", "password": "pass1234"})
        cid = new_contest(client, "混雑するコンテスト")
        create_team(client, cid, "混雑チーム")
        yield client, new_problem(client, cid, "A")


def send(client, pid, kind, name="1"):
    """提出か、テストケース・画像のアップロードを 1 件送る。"""
    if kind == "submit":
        return submit(client, pid)
    files = {
        "testcases": [(f"{name}.in", b"1\n"), (f"{name}.out", b"1\n")],
        "assets": [(f"{name}.png", PNG_1PX)],
    }[kind]
    return client.post(f"/admin/problems/{pid}/{kind}", files=[("files", f) for f in files])


def test_every_route_is_a_plain_function():
    """async def のルートで DB を待つと、その間サイト全体が止まる。ルートは全て def で書く。"""
    modules = [importlib.import_module(f"app.routes.{m.name}") for m in pkgutil.iter_modules(routes.__path__)]
    endpoints = {f"{m.__name__}.{r.endpoint.__name__}": r.endpoint for m in modules for r in m.router.routes}
    assert "app.routes.public.submit" in endpoints
    assert [name for name, f in endpoints.items() if inspect.iscoroutinefunction(f)] == []


@pytest.mark.parametrize("kind", ["submit", "testcases", "assets"])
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


@pytest.mark.parametrize("kind", ["testcases", "assets"])
def test_uploading_twice_at_once_does_not_fail(site, kind):
    """アップロードの二度押しで、同じ名前の登録が重なっても失敗しない。"""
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
    assert [r.status_code for r in responses] == [200, 200]


def test_pages_do_not_load_hidden_test_cases(site):
    """サンプル以外のケースは大きいことがある。画面を開くたびに中身を読み込むと、人数分のメモリが要る。"""
    client, _ = site
    pid = new_problem(client, new_contest(client, "大きいケースのコンテスト"), "A")
    client.post(f"/admin/problems/{pid}/samples", data={"input_text": "sample-in", "output_text": "sample-out"})
    client.post(f"/admin/problems/{pid}/testcases", files=[
        ("files", ("big.in", b"9" * 54321 + b"\n")), ("files", ("big.out", b"8" * 43210 + b"\n"))])
    loaded = []

    def record(target, context, attrs):
        if attrs and "input_data" in attrs:
            loaded.append(target.name)

    event.listen(Testcase, "refresh", record)
    try:
        page = client.get(f"/problems/{pid}").text
        assert "sample-in" in page and "sample-out" in page and "99999" not in page
        page = client.get(f"/admin/problems/{pid}").text
        assert "54322 B" in page and "43211 B" in page and "sample-in" in page
        client.get(f"/admin/problems/{pid}/generate")
        client.post(f"/admin/problems/{pid}/testcases", files=[("files", ("big.in", b"1\n")), ("files", ("big.out", b"2\n"))])
    finally:
        event.remove(Testcase, "refresh", record)
    assert set(loaded) == {"sample1"}
    assert "2 B" in client.get(f"/admin/problems/{pid}").text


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

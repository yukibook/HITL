"""API のテスト: 簡易認証、チャット単位の会話継続、履歴の保存、再起動後の HITL 復元。"""
import asyncio
import base64

import httpx
import pytest

from src import config, server
from src.orchestrator import create_orchestrator
from src.subagent import create_travel_agent
from src.workflow import build_workflow

from .fakes import ScriptedClient, call, text

BOOK = dict(flight_id="FL-102", hotel_id="HT-OSA-1", nights=2, contact_email="taro@example.com")


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CHECKPOINT_DIR", tmp_path)
    monkeypatch.setattr(config, "DEMO_USERNAME", "")
    monkeypatch.setattr(config, "DEMO_PASSWORD", "")
    server.CHATS.clear()
    yield
    server.CHATS.clear()


def use_scripts(monkeypatch, orch_script, travel_script):
    """次に作られる Workflow を台本クライアントで動かす。作ったクライアントを返す。"""
    made = {}

    def factory(storage, sessions=None):
        made["orch"], made["travel"] = ScriptedClient(orch_script), ScriptedClient(travel_script)
        return build_workflow(create_orchestrator(made["orch"]), create_travel_agent(made["travel"]), storage, sessions)

    monkeypatch.setattr(server, "new_workflow", factory)
    monkeypatch.setattr(server, "get_client", lambda: None)
    return made


def client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://test")


async def wait_status(c, chat_id, status):
    for _ in range(300):
        st = (await c.get("/api/state")).json()
        chats = {x["chat_id"]: x for x in st["chats"]}
        if chats.get(chat_id, {}).get("status") == status:
            return st
        await asyncio.sleep(0.01)
    raise AssertionError(f"status {status} にならない: {chats}")


async def new_chat(c):
    return (await c.post("/api/chats")).json()["chat_id"]


async def test_basic_auth(monkeypatch):
    monkeypatch.setattr(config, "DEMO_USERNAME", "demo")
    monkeypatch.setattr(config, "DEMO_PASSWORD", "s3cret")
    async with client() as c:
        assert (await c.get("/api/state")).status_code == 401
        bad = base64.b64encode(b"demo:wrong").decode()
        assert (await c.get("/api/state", headers={"Authorization": f"Basic {bad}"})).status_code == 401
        good = base64.b64encode(b"demo:s3cret").decode()
        assert (await c.get("/api/state", headers={"Authorization": f"Basic {good}"})).status_code == 200
        assert (await c.get("/healthz")).status_code == 200  # ヘルスチェックは認証不要


async def test_message_without_config_returns_400(monkeypatch):
    monkeypatch.setattr(config, "PROJECT_ENDPOINT", "")
    monkeypatch.setattr(server, "_client", None)
    async with client() as c:
        cid = await new_chat(c)
        r = await c.post(f"/api/chats/{cid}/messages", json={"message": "x"})
        assert r.status_code == 400 and "AZURE_AI_PROJECT_ENDPOINT" in r.json()["detail"]


async def test_multi_turn_conversation_keeps_context(monkeypatch):
    async with client() as c:
        cid = await new_chat(c)
        use_scripts(monkeypatch, [text("指示1"), text("報告1: 予約しました")], [text("BK-1 予約完了")])
        await c.post(f"/api/chats/{cid}/messages", json={"message": "大阪出張を手配して"})
        st = await wait_status(c, cid, "done")
        assert st["chats"][0]["title"] == "大阪出張を手配して"

        # 2 ターン目: 同じチャットで続ける → 1 ターン目の会話がモデルに渡される
        made = use_scripts(monkeypatch, [text("指示2"), text("報告2")], [text("変更完了")])
        await c.post(f"/api/chats/{cid}/messages", json={"message": "やっぱりホテルを変えて"})
        await wait_status(c, cid, "done")
        seen = "\n".join(m.text for m in made["orch"].calls[0])
        assert "大阪出張を手配して" in seen and "報告1: 予約しました" in seen and "やっぱりホテルを変えて" in seen

        # チャットは分かれている: 新しいチャットは前の文脈を持たない
        cid2 = await new_chat(c)
        made = use_scripts(monkeypatch, [text("指示"), text("報告")], [text("完了")])
        await c.post(f"/api/chats/{cid2}/messages", json={"message": "札幌出張"})
        await wait_status(c, cid2, "done")
        assert "大阪出張" not in "\n".join(m.text for m in made["orch"].calls[0])

        events = (await c.get(f"/api/chats/{cid}/events")).json()
        chats = [e["detail"]["text"] for e in events if e["kind"] == "CHAT"]
        assert chats == ["大阪出張を手配して", "報告1: 予約しました", "やっぱりホテルを変えて", "報告2"]
        assert all(e["thread_id"] == cid for e in events)


async def test_hitl_survives_restart_and_history_persists(monkeypatch):
    async with client() as c:
        cid = await new_chat(c)
        use_scripts(monkeypatch, [text("指示")], [call("b1", "book_trip", **BOOK)])
        await c.post(f"/api/chats/{cid}/messages", json={"message": "大阪出張"})
        st = await wait_status(c, cid, "waiting")
        (p,) = st["pending"]
        assert p["tool"] == "book_trip" and p["thread_id"] == cid
        # HITL 待ちの間は新しい発言を受け付けない
        assert (await c.post(f"/api/chats/{cid}/messages", json={"message": "x"})).status_code == 409

    # 再起動を想定: メモリを消し、起動処理で保存内容から復元
    server.CHATS.clear()
    use_scripts(monkeypatch, [text("報告: 完了")], [text("予約完了")])
    await server.restore_pending_runs()
    async with client() as c:
        st = (await c.get("/api/state")).json()
        assert [x["request_id"] for x in st["pending"]] == [p["request_id"]]
        assert st["pending"][0]["created_at"] == p["created_at"]  # 待機開始時刻が保たれる（経過時間表示用）
        r = await c.post("/api/respond", json={"thread_id": cid, "request_id": p["request_id"], "approved": True})
        assert r.status_code == 200
        await wait_status(c, cid, "done")
        titles = [e["title"] for e in (await c.get(f"/api/chats/{cid}/events")).json()]
        # 再起動前の履歴も残っている
        assert titles[0] == "利用者の依頼" and "再起動: チェックポイントから復元" in titles and "orchestrator からの報告" in titles


async def test_done_chats_listed_after_restart(monkeypatch):
    async with client() as c:
        cid = await new_chat(c)
        use_scripts(monkeypatch, [text("指示"), text("報告")], [text("完了")])
        await c.post(f"/api/chats/{cid}/messages", json={"message": "福岡出張"})
        await wait_status(c, cid, "done")
    server.CHATS.clear()
    await server.restore_pending_runs()
    async with client() as c:
        st = (await c.get("/api/state")).json()
        assert [(x["chat_id"], x["title"], x["status"]) for x in st["chats"]] == [(cid, "福岡出張", "done")]


async def test_unknown_ids_404():
    async with client() as c:
        assert (await c.post("/api/respond", json={"thread_id": "nope", "request_id": "x"})).status_code == 404
        assert (await c.get("/api/chats/nope/events")).status_code == 404
        assert (await c.post("/api/chats/nope/messages", json={"message": "x"})).status_code == 404

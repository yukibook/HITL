"""FastAPI サーバー: チャット（会話）単位の管理、HITL 応答、SSE 配信、再起動時の保留復元。

保存レイアウト（CHECKPOINT_DIR 配下。Azure では Azure Files）:
  <chat_id>/meta.json       タイトル・状態・ターン数
  <chat_id>/events.jsonl    タイムライン／チャット履歴
  <chat_id>/sessions.json   直近ターン終了時のエージェントのセッション（次ターンへ引き継ぎ）
  <chat_id>/turn-<n>/       ターンごとの Workflow チェックポイント
"""
import asyncio
import base64
import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from agent_framework import FileCheckpointStorage
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import config
from .events import bus, current_thread, load_events
from .orchestrator import create_orchestrator
from .subagent import create_travel_agent
from .workflow import WORKFLOW_NAME, HitlRequest, HitlResponse, build_workflow, export_sessions

logging.basicConfig(level=logging.INFO)
for noisy in ("azure", "httpx", "httpx2"):  # SDK の HTTP ログは抑える
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("server")
STATIC = Path(__file__).resolve().parent.parent / "static"
BUSY = ("running", "waiting")


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class Chat:
    chat_id: str
    title: str = "新しいチャット"
    status: str = "idle"  # idle / running / waiting / done / error
    created_at: str = field(default_factory=now)
    updated_at: str = field(default_factory=now)
    turns: int = 0
    workflow: object = None
    pending: dict[str, HitlRequest] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def dir(self) -> Path:
        return config.CHECKPOINT_DIR / self.chat_id

    @property
    def turn_dir(self) -> Path:
        # turns=0 の保留は旧形式（チャット直下にチェックポイント）
        return self.dir / f"turn-{self.turns}" if self.turns else self.dir

    def save_meta(self) -> None:
        self.updated_at = now()
        meta = {k: getattr(self, k) for k in ("title", "status", "created_at", "updated_at", "turns")}
        (self.dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    def summary(self) -> dict:
        return {"chat_id": self.chat_id, "title": self.title, "status": self.status, "created_at": self.created_at,
                "updated_at": self.updated_at, "pending": len(self.pending)}


CHATS: dict[str, Chat] = {}
_tasks: set[asyncio.Task] = set()
_client = None


def is_configured() -> bool:
    # .env.example のプレースホルダー（<...>）のままなら未設定扱い
    return bool(config.PROJECT_ENDPOINT and config.MODEL_DEPLOYMENT) and "<" not in config.PROJECT_ENDPOINT


def get_client():
    """Foundry のチャットクライアント（両エージェントで共用）。"""
    global _client
    if _client is None:
        if not is_configured():
            raise RuntimeError(".env に AZURE_AI_PROJECT_ENDPOINT と AZURE_AI_MODEL_DEPLOYMENT_NAME を設定してください")
        from agent_framework.foundry import FoundryChatClient
        from azure.identity import DefaultAzureCredential

        _client = FoundryChatClient(
            project_endpoint=config.PROJECT_ENDPOINT,
            model=config.MODEL_DEPLOYMENT,
            credential=DefaultAzureCredential(),
        )
    return _client


def new_workflow(storage, sessions=None):
    client = get_client()
    return build_workflow(create_orchestrator(client), create_travel_agent(client), storage, sessions)


def load_sessions(chat: Chat) -> dict | None:
    f = chat.dir / "sessions.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


async def drive(chat: Chat, *args, **kwargs) -> None:
    """Workflow を 1 区切り（ターン完了 or HITL 待ち）まで進める。"""
    current_thread.set(chat.chat_id)
    async with chat.lock:
        chat.status = "running"
        chat.save_meta()
        try:
            async for ev in chat.workflow.run(*args, stream=True, **kwargs):
                if ev.type == "request_info":
                    chat.pending[ev.request_id] = ev.data
                elif ev.type == "output":
                    bus.publish("CHAT", "orchestrator からの報告", text=str(ev.data))
            chat.status = "waiting" if chat.pending else "done"
            if chat.status == "done":  # 次のターンへ会話の文脈を引き継ぐ
                (chat.dir / "sessions.json").write_text(json.dumps(export_sessions(chat.workflow), ensure_ascii=False), encoding="utf-8")
        except Exception as exc:  # デモのため画面に表示して継続
            log.exception("workflow failed")
            chat.status = "error"
            bus.publish("SYSTEM", "エラー", error=str(exc))
        chat.save_meta()
        label = {"waiting": "HITL 待ち（チェックポイント保存済み・モデル呼び出しなし）", "done": "ターン完了（続けて入力できます）", "error": "エラー終了（続けて入力できます）"}
        bus.publish("SYSTEM", f"状態: {label.get(chat.status, chat.status)}", status=chat.status)


def spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


def load_chats() -> None:
    """保存済みのチャット一覧（メタ情報のみ）を読み込む。"""
    if not config.CHECKPOINT_DIR.exists():
        return
    for d in config.CHECKPOINT_DIR.iterdir():
        meta_file = d / "meta.json"
        if d.name in CHATS or not meta_file.exists():
            continue
        m = json.loads(meta_file.read_text(encoding="utf-8"))
        CHATS[d.name] = Chat(d.name, m.get("title", "無題"), m.get("status", "done"), m.get("created_at", now()),
                             m.get("updated_at", m.get("created_at", now())), m.get("turns", 0))


async def restore_pending_runs() -> None:
    """起動時: 未完了のチャットを最新チェックポイントから復元（保留中の要求が再発行される）。"""
    load_chats()
    for chat in list(CHATS.values()):
        if chat.status not in BUSY or chat.workflow is not None:
            continue
        storage = FileCheckpointStorage(chat.turn_dir)
        latest = await storage.get_latest(workflow_name=WORKFLOW_NAME)
        if latest is None:
            chat.status = "error"
            chat.save_meta()
            continue
        try:
            chat.workflow = new_workflow(storage, load_sessions(chat))
        except RuntimeError as exc:
            bus.publish("SYSTEM", "保留中の会話を復元できません", error=str(exc), thread_id=chat.chat_id)
            return
        bus.publish("SYSTEM", "再起動: チェックポイントから復元", checkpoint_id=latest.checkpoint_id, thread_id=chat.chat_id)
        await drive(chat, checkpoint_id=latest.checkpoint_id)


@asynccontextmanager
async def lifespan(_app):
    config.CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    await restore_pending_runs()
    yield


app = FastAPI(title="HITL Demo", lifespan=lifespan)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    """簡易認証: DEMO_USERNAME / DEMO_PASSWORD が両方設定されている時だけ有効。"""
    user, pw = config.DEMO_USERNAME, config.DEMO_PASSWORD
    if user and pw and request.url.path != "/healthz":
        ok = False
        header = request.headers.get("authorization", "")
        if header.lower().startswith("basic "):
            try:
                u, _, p = base64.b64decode(header[6:]).decode("utf-8").partition(":")
                ok = secrets.compare_digest(u, user) & secrets.compare_digest(p, pw)
            except ValueError:
                ok = False
        if not ok:
            return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="hitl-demo"'})
    return await call_next(request)


class MessageIn(BaseModel):
    message: str


class RespondIn(BaseModel):
    thread_id: str
    request_id: str
    approved: bool = True
    answer: str = ""
    reason: str = ""


def get_chat(chat_id: str) -> Chat:
    chat = CHATS.get(chat_id)
    if chat is None:
        raise HTTPException(404, "チャットが見つかりません")
    return chat


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.post("/api/chats")
async def create_chat():
    chat = Chat(uuid.uuid4().hex[:8])
    chat.dir.mkdir(parents=True, exist_ok=True)
    chat.save_meta()
    CHATS[chat.chat_id] = chat
    return chat.summary()


@app.get("/api/chats/{chat_id}/events")
async def chat_events(chat_id: str):
    get_chat(chat_id)
    return load_events(chat_id)


@app.post("/api/chats/{chat_id}/messages")
async def post_message(chat_id: str, body: MessageIn):
    """チャットに発言する。前のターンの文脈を引き継いだ新しいターンを開始。"""
    chat = get_chat(chat_id)
    if chat.status in BUSY:
        raise HTTPException(409, "このチャットは処理中または HITL 待ちです。保留中の要求に先に対応してください")
    try:
        get_client()  # 未設定なら何も作らずにエラーにする
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    if chat.turns == 0 or chat.title == "新しいチャット":
        chat.title = body.message.strip().splitlines()[0][:40] or chat.title
    chat.turns += 1
    chat.workflow = new_workflow(FileCheckpointStorage(chat.turn_dir), load_sessions(chat))
    chat.status = "running"
    chat.save_meta()
    bus.publish("CHAT", "利用者の依頼", text=body.message, thread_id=chat.chat_id)
    spawn(drive(chat, body.message))
    return chat.summary()


@app.post("/api/respond")
async def respond(body: RespondIn):
    chat = CHATS.get(body.thread_id)
    if chat is None or body.request_id not in chat.pending:
        raise HTTPException(404, "該当する保留中の要求がありません")
    chat.pending.pop(body.request_id)
    resp = HitlResponse(approved=body.approved, answer=body.answer, reason=body.reason)
    spawn(drive(chat, responses={body.request_id: resp}))
    return {"ok": True}


@app.get("/api/state")
async def state():
    chats = sorted(CHATS.values(), key=lambda c: c.updated_at, reverse=True)
    pending = [dict(asdict(r), thread_id=c.chat_id, thread_title=c.title) for c in chats for r in c.pending.values()]
    return {"configured": is_configured(), "budget_limit": config.BUDGET_LIMIT, "pending": pending,
            "chats": [c.summary() for c in chats]}


@app.get("/api/events")
async def events(request: Request):
    """全チャットのライブイベント（過去分は /api/chats/{id}/events から取得）。"""

    async def stream():
        q = bus.subscribe()
        try:
            yield ": connected\n\n"
            while not await request.is_disconnected():
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15)
                    yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")

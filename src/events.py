"""画面のタイムラインへ流すイベントバス（SSE 配信）。チャットごとに events.jsonl へ保存し、再起動後も履歴を表示する。"""
import asyncio
import contextvars
import json
import time
from datetime import datetime, timezone
from typing import Any

from . import config

# 実行中のチャット ID。asyncio タスク単位で引き継がれる
current_thread: contextvars.ContextVar[str] = contextvars.ContextVar("current_thread", default="-")

KINDS = ("AGENT", "TOOL", "HOOK", "HITL", "CHAT", "SYSTEM")


def events_file(chat_id: str):
    return config.CHECKPOINT_DIR / chat_id / "events.jsonl"


def load_events(chat_id: str) -> list[dict[str, Any]]:
    f = events_file(chat_id)
    if not f.exists():
        return []
    return [json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip()]


class EventBus:
    def __init__(self, history: int = 500) -> None:
        self._subscribers: set[asyncio.Queue] = set()
        self._history: list[dict[str, Any]] = []
        self._max = history
        self._last_id = 0

    def _next_id(self) -> int:
        # 再起動をまたいでも増え続ける ID（画面側の重複排除用）
        self._last_id = max(self._last_id + 1, time.time_ns())
        return self._last_id

    def publish(self, kind: str, title: str, **detail: Any) -> dict[str, Any]:
        event = {
            "id": self._next_id(),
            "ts": datetime.now(timezone.utc).isoformat(),
            "thread_id": detail.pop("thread_id", None) or current_thread.get(),
            "kind": kind,
            "title": title,
            "detail": detail,
        }
        self._history = (self._history + [event])[-self._max :]
        f = events_file(event["thread_id"])
        if event["thread_id"] != "-" and f.parent.exists():
            with f.open("a", encoding="utf-8") as fp:
                fp.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
        for q in list(self._subscribers):
            q.put_nowait(event)
        return event

    def history(self) -> list[dict[str, Any]]:
        return list(self._history)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)


bus = EventBus()

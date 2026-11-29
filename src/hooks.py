"""フック（ミドルウェア）。発火はすべてイベントバス経由で画面のタイムラインに表示する。"""
import json
import logging
import re
import time
from typing import Any

from agent_framework import AgentMiddleware, FunctionMiddleware

from . import config, tools
from .events import bus

log = logging.getLogger("audit")

_EMAIL = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
_PHONE = re.compile(r"(?<!\d)(?:\+81[- ]?|0)\d{1,4}[- ]?\d{1,4}[- ]?\d{3,4}(?!\d)")


def mask_pii(text: str) -> str:
    """メールアドレスと電話番号をマスクする（ログ出力用）。"""
    text = _EMAIL.sub(lambda m: f"{m.group(1)}***@{m.group(2)}", text)
    return _PHONE.sub(lambda m: re.sub(r"\d", "*", m.group(0)[:-4]) + m.group(0)[-4:], text)


def _dump(value: Any) -> str:
    if isinstance(value, list) and value and hasattr(value[0], "type"):  # list[Content]
        value = [getattr(c, "result", None) or getattr(c, "text", None) or c.type for c in value]
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except TypeError:
        return str(value)


class AuditMiddleware(FunctionMiddleware):
    """監査ログ: ツール名・引数・結果・所要時間を記録（個人情報はマスク）。"""

    async def process(self, context, call_next) -> None:
        name = context.function.name
        args = mask_pii(_dump(dict(context.arguments or {})))
        bus.publish("TOOL", f"▶ {name} 実行開始", arguments=args)
        started = time.perf_counter()
        try:
            await call_next()
        except Exception as exc:
            ms = round((time.perf_counter() - started) * 1000)
            bus.publish("TOOL", f"✖ {name} 失敗", error=mask_pii(str(exc)), duration_ms=ms)
            raise
        ms = round((time.perf_counter() - started) * 1000)
        result = mask_pii(_dump(context.result))
        log.info("tool=%s args=%s result=%s duration_ms=%s", name, args, result, ms)
        bus.publish("TOOL", f"■ {name} 完了", result=result, duration_ms=ms)
        bus.publish("HOOK", "監査ログ記録", hook="audit", tool=name, duration_ms=ms)


class PolicyMiddleware(FunctionMiddleware):
    """ポリシーチェック: book_trip の合計金額が上限を超える場合は実行せずブロックする。"""

    def __init__(self, limit: int | None = None) -> None:
        self.limit = limit if limit is not None else config.BUDGET_LIMIT

    async def process(self, context, call_next) -> None:
        if context.function.name == "book_trip":
            a = context.arguments or {}
            try:
                total = tools.quote_total(a.get("flight_id", ""), a.get("hotel_id"), int(a.get("nights") or 0))
            except ValueError as exc:
                total, reason = None, str(exc)
            else:
                reason = None
            if total is not None and total > self.limit:
                reason = f"ポリシー違反: 合計 {total:,} 円が上限 {self.limit:,} 円を超えるため予約をブロックしました。より安いプランを検討してください。"
            if reason:
                bus.publish("HOOK", "ポリシーチェック: ブロック", hook="policy", tool="book_trip", reason=reason)
                context.result = reason  # call_next を呼ばない＝ツールは実行されない
                return
            bus.publish("HOOK", "ポリシーチェック: OK", hook="policy", tool="book_trip", total=total, limit=self.limit)
        await call_next()


class PostBookingNotifyMiddleware(FunctionMiddleware):
    """事後フック: book_trip 成功後に通知（モック。タイムライン表示のみ）。"""

    async def process(self, context, call_next) -> None:
        await call_next()
        if context.function.name == "book_trip" and "booking_id" in _dump(context.result):
            bus.publish("HOOK", "事後フック: 予約完了を関係者へ通知（モック）", hook="post_booking", result=mask_pii(_dump(context.result)))


class AgentLogMiddleware(AgentMiddleware):
    """エージェントの実行開始・終了ログ。"""

    async def process(self, context, call_next) -> None:
        name = context.agent.name
        bus.publish("AGENT", f"{name} 開始", agent=name)
        await call_next()
        pending = len(getattr(context.result, "user_input_requests", None) or [])
        suffix = f"（HITL 待ち {pending} 件で一時停止）" if pending else ""
        bus.publish("AGENT", f"{name} 終了{suffix}", agent=name)


def function_middlewares() -> list:
    # 外側から順に: 監査 → ポリシー → 事後フック → ツール本体
    return [AuditMiddleware(), PolicyMiddleware(), PostBookingNotifyMiddleware()]

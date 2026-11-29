"""Workflow: オーケストレーター ⇄ 出張手配担当。HITL は request_info で一時停止し、チェックポイントに保存される。"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from agent_framework import (
    AgentSession,
    Content,
    Executor,
    Message,
    WorkflowBuilder,
    WorkflowContext,
    handler,
    register_checkpoint_type,
    response_handler,
)
from typing_extensions import Never

from . import tools
from .events import bus

WORKFLOW_NAME = "travel-demo"


@dataclass
class TravelTask:
    instruction: str


@dataclass
class TravelResult:
    text: str


@dataclass
class HitlRequest:
    """画面に出す HITL 要求。kind = question（ask_human）/ approval（承認必須ツール）。"""

    request_id: str
    kind: str
    tool: str
    arguments: dict[str, Any]
    question: str = ""
    amount: int | None = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class HitlResponse:
    approved: bool = True
    answer: str = ""
    reason: str = ""


for _t in (TravelTask, TravelResult, HitlRequest, HitlResponse):
    register_checkpoint_type(_t)


def to_hitl_request(req: Content) -> HitlRequest:
    call = req.function_call
    args = call.parse_arguments() or {}
    if call.name == "ask_human":
        return HitlRequest(req.id, "question", call.name, args, question=str(args.get("question", "")))
    amount = None
    if call.name == "book_trip":
        try:
            amount = tools.quote_total(args.get("flight_id", ""), args.get("hotel_id"), int(args.get("nights") or 0))
        except ValueError:
            pass
    return HitlRequest(req.id, "approval", call.name, args, amount=amount)


def build_response_contents(req: Content, hitl: HitlRequest, resp: HitlResponse, session: AgentSession) -> list[Content]:
    """HITL 応答をエージェントへ返す Content に変換する。"""
    if hitl.kind == "question":
        # 回答を session.state に入れて ask_human を承認 → ask_human 本体が回答を返す
        session.state.setdefault("human_answers", {})[hitl.question] = resp.answer
        return [req.to_function_approval_response(True)]
    contents = [req.to_function_approval_response(resp.approved)]
    if not resp.approved:
        # フレームワークの却下応答には理由欄がないため、テキストで同梱する
        contents.append(Content.from_text(f"{hitl.tool} は利用者に却下されました。却下理由: {resp.reason or '（理由なし）'}"))
    return contents


def _session(agent, saved: dict | None) -> AgentSession:
    # 前のターンのセッション（会話の文脈）があれば引き継ぐ
    return AgentSession.from_dict(saved) if saved else agent.create_session()


class OrchestratorExecutor(Executor):
    def __init__(self, agent, saved_session: dict | None = None) -> None:
        super().__init__(id="orchestrator")
        self.agent = agent
        self.session = _session(agent, saved_session)

    @handler
    async def on_request(self, text: str, ctx: WorkflowContext[TravelTask]) -> None:
        r = await self.agent.run(f"【利用者の依頼】\n{text}", session=self.session)
        bus.publish("AGENT", "orchestrator → travel_agent 作業指示", instruction=r.text)
        await ctx.send_message(TravelTask(r.text))

    @handler
    async def on_result(self, result: TravelResult, ctx: WorkflowContext[Never, str]) -> None:
        r = await self.agent.run(f"【出張手配担当からの結果】\n{result.text}", session=self.session)
        await ctx.yield_output(r.text)

    async def on_checkpoint_save(self) -> dict[str, Any]:
        return {"session": self.session.to_dict()}

    async def on_checkpoint_restore(self, state: dict[str, Any]) -> None:
        self.session = AgentSession.from_dict(state["session"])


class TravelAgentExecutor(Executor):
    def __init__(self, agent, saved_session: dict | None = None) -> None:
        super().__init__(id="travel_agent")
        self.agent = agent
        self.session = _session(agent, saved_session)
        self.pending: dict[str, dict] = {}  # request_id -> 承認要求 Content（dict）
        self.replies: list[dict] = []  # 揃うまで溜める応答 Content（dict）

    @handler
    async def on_task(self, task: TravelTask, ctx: WorkflowContext[TravelResult]) -> None:
        await self._run(task.instruction, ctx)

    @response_handler
    async def on_hitl(self, original_request: HitlRequest, response: HitlResponse, ctx: WorkflowContext[TravelResult]) -> None:
        req = Content.from_dict(self.pending.pop(original_request.request_id))
        result = "回答" if original_request.kind == "question" else ("承認" if response.approved else "却下")
        bus.publish("HITL", f"{original_request.tool}: {result}", answer=response.answer, reason=response.reason)
        self.replies += [c.to_dict() for c in build_response_contents(req, original_request, response, self.session)]
        if self.pending:  # 同時に複数の要求が出ている場合は全部揃うまで待つ
            return
        contents, self.replies = [Content.from_dict(c) for c in self.replies], []
        await self._run([Message(role="user", contents=contents)], ctx)

    async def _run(self, messages, ctx: WorkflowContext[TravelResult]) -> None:
        r = await self.agent.run(messages, session=self.session)
        requests = [q for q in r.user_input_requests if q.type == "function_approval_request"]
        if not requests:
            await ctx.send_message(TravelResult(r.text))
            return
        for q in requests:
            hitl = to_hitl_request(q)
            self.pending[q.id] = q.to_dict()
            label = "質問" if hitl.kind == "question" else "承認待ち"
            bus.publish("HITL", f"{hitl.tool}: {label}（一時停止）", question=hitl.question, arguments=hitl.arguments, amount=hitl.amount)
            await ctx.request_info(hitl, HitlResponse, request_id=q.id)

    async def on_checkpoint_save(self) -> dict[str, Any]:
        return {"session": self.session.to_dict(), "pending": self.pending, "replies": self.replies}

    async def on_checkpoint_restore(self, state: dict[str, Any]) -> None:
        self.session = AgentSession.from_dict(state["session"])
        self.pending = dict(state.get("pending", {}))
        self.replies = list(state.get("replies", []))


def build_workflow(orchestrator_agent, travel_agent, checkpoint_storage, sessions: dict | None = None):
    """1 ターン分の Workflow を作る。sessions は前ターン終了時の export_sessions() の値。"""
    sessions = sessions or {}
    orch = OrchestratorExecutor(orchestrator_agent, sessions.get("orchestrator"))
    travel = TravelAgentExecutor(travel_agent, sessions.get("travel_agent"))
    return (
        WorkflowBuilder(name=WORKFLOW_NAME, start_executor=orch, checkpoint_storage=checkpoint_storage)
        .add_edge(orch, travel)
        .add_edge(travel, orch)
        .build()
    )


def export_sessions(workflow) -> dict:
    """ターン終了時に両エージェントのセッションを取り出す（次のターンへ引き継ぐ）。"""
    return {eid: workflow.executors[eid].session.to_dict() for eid in ("orchestrator", "travel_agent")}

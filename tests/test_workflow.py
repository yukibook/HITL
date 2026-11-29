"""Workflow（HITL・承認・却下・チェックポイント再開）のテスト。モデルは台本クライアントで代替。"""
from agent_framework import FileCheckpointStorage

from src.orchestrator import create_orchestrator
from src.subagent import create_travel_agent
from src.workflow import HitlRequest, HitlResponse, build_workflow

from .fakes import ScriptedClient, all_text, call, function_results, text

BOOK = dict(flight_id="FL-102", hotel_id="HT-OSA-1", nights=2, contact_email="taro@example.com")


def make(storage, orch_script, travel_script):
    orch, travel = ScriptedClient(orch_script), ScriptedClient(travel_script)
    wf = build_workflow(create_orchestrator(orch), create_travel_agent(travel), storage)
    return wf, orch, travel


async def collect(stream):
    requests, outputs = {}, []
    async for ev in stream:
        if ev.type == "request_info":
            requests[ev.request_id] = ev.data
        elif ev.type == "output":
            outputs.append(ev.data)
    return requests, outputs


async def test_question_then_approval_then_report(tmp_path):
    storage = FileCheckpointStorage(tmp_path)
    wf, orch, travel = make(
        storage,
        [text("指示: 大阪出張。日程は不明"), text("報告: 予約しました")],
        [call("q1", "ask_human", question="出張日は？"), call("b1", "book_trip", **BOOK), text("BK 完了")],
    )
    reqs, _ = await collect(wf.run("大阪に出張したい", stream=True))
    (rid, req), = reqs.items()
    assert isinstance(req, HitlRequest) and req.kind == "question" and req.question == "出張日は？"

    # 回答 → ask_human の結果として回答文字列がモデルに渡る
    reqs, _ = await collect(wf.run(responses={rid: HitlResponse(answer="12/10〜12/12")}, stream=True))
    assert function_results(travel)["q1"] == "12/10〜12/12"
    (rid, req), = reqs.items()
    assert req.kind == "approval" and req.tool == "book_trip" and req.amount == 24000 + 9800 * 2

    _, outputs = await collect(wf.run(responses={rid: HitlResponse(approved=True)}, stream=True))
    assert outputs == ["報告: 予約しました"]
    assert "booking_id" in str(function_results(travel)["b1"])
    assert "BK 完了" in all_text(orch)  # サブエージェントの結果がオーケストレーターへ渡る


async def test_reject_with_reason_is_passed_to_agent(tmp_path):
    wf, _, travel = make(
        FileCheckpointStorage(tmp_path),
        [text("指示"), text("報告")],
        [call("b1", "book_trip", **BOOK), text("再計画しました")],
    )
    reqs, _ = await collect(wf.run("依頼", stream=True))
    rid = next(iter(reqs))
    _, outputs = await collect(wf.run(responses={rid: HitlResponse(approved=False, reason="ホテルは駅近にして")}, stream=True))
    assert outputs == ["報告"]
    seen = all_text(travel)
    assert "却下理由: ホテルは駅近にして" in seen
    assert "rejected" in str(function_results(travel)["b1"])  # ツールは実行されていない


async def test_resume_from_checkpoint_after_restart(tmp_path):
    storage = FileCheckpointStorage(tmp_path)
    wf, _, _ = make(storage, [text("指示")], [call("b1", "book_trip", **BOOK)])
    reqs, _ = await collect(wf.run("依頼", stream=True))
    rid = next(iter(reqs))

    # サーバー再起動を想定: 新しいインスタンスを作り、最新チェックポイントから復元
    storage2 = FileCheckpointStorage(tmp_path)
    latest = await storage2.get_latest(workflow_name=wf.name)
    wf2, orch2, travel2 = make(storage2, [text("報告: 再開後に完了")], [text("予約完了")])
    reqs2, _ = await collect(wf2.run(checkpoint_id=latest.checkpoint_id, stream=True))
    assert rid in reqs2 and reqs2[rid].tool == "book_trip"  # 保留中の要求が再発行される
    assert travel2.calls == [] and orch2.calls == []  # 復元だけではモデルを呼ばない

    _, outputs = await collect(wf2.run(responses={rid: HitlResponse(approved=True)}, stream=True))
    assert outputs == ["報告: 再開後に完了"]
    assert "booking_id" in str(function_results(travel2)["b1"])


async def test_policy_block_inside_workflow(tmp_path):
    wf, _, travel = make(
        FileCheckpointStorage(tmp_path),
        [text("指示"), text("報告: 予算超過")],
        [call("b1", "book_trip", flight_id="FL-202", hotel_id="HT-FUK-2", nights=3, contact_email="a@b.jp"), text("予算超過で中止")],
    )
    reqs, _ = await collect(wf.run("依頼", stream=True))
    rid = next(iter(reqs))
    _, outputs = await collect(wf.run(responses={rid: HitlResponse(approved=True)}, stream=True))
    assert "ポリシー違反" in str(function_results(travel)["b1"])
    assert outputs == ["報告: 予算超過"]

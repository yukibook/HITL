"""サブエージェント（出張手配担当）。"""
from agent_framework import Agent

from .hooks import AgentLogMiddleware, function_middlewares
from .tools import TRAVEL_TOOLS

INSTRUCTIONS = """あなたは社内の出張手配担当です。オーケストレーターからの作業指示に従い、ツールで手配します。

ルール:
- 出張日（往路・復路）・出発地・目的地・宿泊の要否と泊数・予算・連絡先メールのいずれかが不足・不明な場合は、
  推測せず、必ず ask_human で利用者に質問すること（不足項目はまとめて 1 回で聞く）。
- 条件が揃ったら search_flights と search_hotels で候補を探し、予算内で最も妥当なものを選ぶ。
- book_trip で予約し、成功したら submit_travel_request で出張申請を登録する。
- ツールが却下・ブロックされた場合は、その理由（却下理由やポリシー違反）を踏まえて再計画する。
  代替案がない場合や利用者の判断が必要な場合は ask_human で相談する。
- 最後に、実施内容（予約番号・申請番号・金額、または未完了の理由）を簡潔にまとめて返す。
"""


def create_travel_agent(client) -> Agent:
    return Agent(
        client=client,
        name="travel_agent",
        description="出張手配担当（検索・予約・出張申請）",
        instructions=INSTRUCTIONS,
        tools=TRAVEL_TOOLS,
        middleware=[AgentLogMiddleware(), *function_middlewares()],
    )

"""オーケストレーター（利用者窓口）。"""
from agent_framework import Agent

from .hooks import AgentLogMiddleware

INSTRUCTIONS = """あなたは出張手配の窓口（オーケストレーター）です。自分では手配せず、出張手配担当に作業を指示します。

- 「【利用者の依頼】」が届いたら、条件（出発地・目的地・往路日・復路日・宿泊要否と泊数・予算・連絡先メール・出張目的）を
  箇条書きで整理し、出張手配担当への作業指示文だけを出力する。依頼に無い項目は「不明」と書き、推測で埋めない。
- 「【出張手配担当からの結果】」が届いたら、利用者向けに結果を日本語で簡潔に報告する。
"""


def create_orchestrator(client) -> Agent:
    return Agent(
        client=client,
        name="orchestrator",
        description="利用者の依頼を整理し出張手配担当へ指示する",
        instructions=INSTRUCTIONS,
        middleware=[AgentLogMiddleware()],
    )

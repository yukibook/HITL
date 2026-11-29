"""モデルを使わないテスト用の台本どおりに応答するチャットクライアント。"""
from agent_framework import BaseChatClient, ChatMiddlewareLayer, ChatResponse, Content, FunctionInvocationLayer, Message


class ScriptedClient(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    def __init__(self, script: list[Message]) -> None:
        super().__init__()
        self.script = list(script)
        self.calls: list[list[Message]] = []  # モデルに渡されたメッセージ（呼び出しごと）

    async def _respond(self, messages):
        self.calls.append(list(messages))
        return ChatResponse(messages=[self.script.pop(0)])

    def _inner_get_response(self, *, messages, stream, options, **kwargs):
        return self._respond(messages)


def call(call_id: str, name: str, **args) -> Message:
    return Message(role="assistant", contents=[Content.from_function_call(call_id, name, arguments=args)])


def text(t: str) -> Message:
    return Message(role="assistant", contents=[t])


def function_results(client: ScriptedClient) -> dict[str, object]:
    """最後の呼び出しで見えている call_id → ツール結果。"""
    return {c.call_id: c.result for m in client.calls[-1] for c in m.contents if c.type == "function_result"}


def all_text(client: ScriptedClient) -> str:
    return "\n".join(m.text for m in client.calls[-1])

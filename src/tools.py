"""出張手配サブエージェントのツール。外部連携はすべてモック（固定データ・メモリ保存）。"""
import itertools
from typing import Annotated

from agent_framework import FunctionInvocationContext, tool
from pydantic import Field

# 往復航空券（円）
FLIGHTS = [
    {"flight_id": "FL-101", "origin": "東京", "destination": "大阪", "airline": "ANA", "price": 26000},
    {"flight_id": "FL-102", "origin": "東京", "destination": "大阪", "airline": "JAL", "price": 24000},
    {"flight_id": "FL-201", "origin": "東京", "destination": "福岡", "airline": "ANA", "price": 42000},
    {"flight_id": "FL-202", "origin": "東京", "destination": "福岡", "airline": "JAL(ビジネス)", "price": 88000},
    {"flight_id": "FL-301", "origin": "大阪", "destination": "札幌", "airline": "ANA", "price": 48000},
    {"flight_id": "FL-401", "origin": "東京", "destination": "札幌", "airline": "JAL", "price": 45000},
]

# ホテル（1 泊あたり・円）
HOTELS = [
    {"hotel_id": "HT-OSA-1", "city": "大阪", "name": "ビジネスイン梅田", "price_per_night": 9800},
    {"hotel_id": "HT-OSA-2", "city": "大阪", "name": "グランドリバー大阪", "price_per_night": 28000},
    {"hotel_id": "HT-FUK-1", "city": "福岡", "name": "博多ステーションホテル", "price_per_night": 9500},
    {"hotel_id": "HT-FUK-2", "city": "福岡", "name": "ラグジュアリー天神（最高級）", "price_per_night": 48000},
    {"hotel_id": "HT-SPK-1", "city": "札幌", "name": "札幌センターホテル", "price_per_night": 11000},
]

BOOKINGS: dict[str, dict] = {}
REQUESTS: dict[str, dict] = {}
_seq = itertools.count(1)


def quote_total(flight_id: str, hotel_id: str | None, nights: int) -> int:
    """予約内容から合計金額を算出（ポリシーフックと承認画面でも使用）。"""
    flight = next((f for f in FLIGHTS if f["flight_id"] == flight_id), None)
    hotel = next((h for h in HOTELS if h["hotel_id"] == hotel_id), None) if hotel_id else None
    if flight is None:
        raise ValueError(f"不明な flight_id: {flight_id}")
    if hotel_id and hotel is None:
        raise ValueError(f"不明な hotel_id: {hotel_id}")
    return flight["price"] + (hotel["price_per_night"] * nights if hotel else 0)


@tool
def search_flights(
    origin: Annotated[str, Field(description="出発地（例: 東京）")],
    destination: Annotated[str, Field(description="目的地（例: 大阪）")],
    depart_date: Annotated[str, Field(description="往路日 YYYY-MM-DD")],
    return_date: Annotated[str, Field(description="復路日 YYYY-MM-DD")],
) -> list[dict]:
    """往復航空券を検索する（承認不要）。"""
    hits = [f for f in FLIGHTS if f["origin"] == origin and f["destination"] == destination]
    return [dict(f, depart_date=depart_date, return_date=return_date) for f in hits]


@tool
def search_hotels(
    city: Annotated[str, Field(description="宿泊都市（例: 大阪）")],
    check_in: Annotated[str, Field(description="チェックイン日 YYYY-MM-DD")],
    nights: Annotated[int, Field(description="泊数")],
) -> list[dict]:
    """ホテルを検索する（承認不要）。"""
    return [dict(h, check_in=check_in, nights=nights, total=h["price_per_night"] * nights) for h in HOTELS if h["city"] == city]


@tool(approval_mode="always_require")
def ask_human(
    question: Annotated[str, Field(description="利用者への質問（不足している情報をまとめて聞く）")],
    ctx: FunctionInvocationContext,
) -> str:
    """不明点を利用者に質問する。実行前にワークフローが一時停止し、画面で回答を受け付ける。"""
    # 回答はワークフロー側が session.state に格納してから再開する
    answers = ctx.session.state.get("human_answers", {}) if ctx.session else {}
    return answers.get(question, "（回答なし）")


@tool(approval_mode="always_require")
def book_trip(
    flight_id: Annotated[str, Field(description="search_flights の flight_id")],
    hotel_id: Annotated[str | None, Field(description="search_hotels の hotel_id。宿泊不要なら null")],
    nights: Annotated[int, Field(description="泊数（宿泊不要なら 0）")],
    contact_email: Annotated[str, Field(description="出張者の連絡先メールアドレス")],
) -> dict:
    """航空券とホテルの予約を確定する（承認必須）。"""
    total = quote_total(flight_id, hotel_id, nights)
    booking_id = f"BK-{next(_seq):04d}"
    BOOKINGS[booking_id] = {"flight_id": flight_id, "hotel_id": hotel_id, "nights": nights, "contact_email": contact_email, "total": total}
    return {"booking_id": booking_id, "total": total, "status": "confirmed"}


@tool(approval_mode="always_require")
def submit_travel_request(
    booking_id: Annotated[str, Field(description="book_trip の booking_id")],
    purpose: Annotated[str, Field(description="出張目的")],
) -> dict:
    """社内の出張申請を登録する（承認必須・モック）。"""
    # 予約データはメモリ上のモックで再起動時に消えるため、存在チェックはしない（放置→再起動の確認を妨げないため）
    request_id = f"TR-{next(_seq):04d}"
    REQUESTS[request_id] = {"booking_id": booking_id, "purpose": purpose}
    return {"request_id": request_id, "status": "submitted"}


TRAVEL_TOOLS = [search_flights, search_hotels, ask_human, book_trip, submit_travel_request]

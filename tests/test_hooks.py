"""フック（ミドルウェア）の単体テスト。"""
from types import SimpleNamespace

import pytest

from src import tools
from src.events import bus
from src.hooks import AuditMiddleware, PolicyMiddleware, PostBookingNotifyMiddleware, mask_pii


def ctx(name, **arguments):
    return SimpleNamespace(function=SimpleNamespace(name=name), arguments=arguments, result=None)


def recorder(context, result):
    calls = []

    async def call_next():
        calls.append(True)
        context.result = result

    return call_next, calls


def titles_since(start):
    return [e["title"] for e in bus.history() if e["id"] > start]


def last_id():
    h = bus.history()
    return h[-1]["id"] if h else 0


def test_mask_pii():
    s = mask_pii("連絡先 taro.yamada@example.co.jp / 090-1234-5678 / 0312345678")
    assert "taro.yamada" not in s and "t***@example.co.jp" in s
    assert "***-****-5678" in s and "******5678" in s


async def test_policy_blocks_over_budget():
    c = ctx("book_trip", flight_id="FL-202", hotel_id="HT-FUK-2", nights=3, contact_email="a@b.jp")
    nxt, calls = recorder(c, "should not run")
    start = last_id()
    await PolicyMiddleware(limit=100_000).process(c, nxt)
    assert calls == []  # ツール本体は実行されない
    assert "ポリシー違反" in c.result and "232,000" in c.result
    assert "ポリシーチェック: ブロック" in titles_since(start)


async def test_policy_allows_within_budget():
    c = ctx("book_trip", flight_id="FL-102", hotel_id="HT-OSA-1", nights=2, contact_email="a@b.jp")
    nxt, calls = recorder(c, {"booking_id": "BK-1"})
    await PolicyMiddleware(limit=100_000).process(c, nxt)
    assert calls == [True]


async def test_policy_ignores_other_tools():
    c = ctx("search_flights", origin="東京", destination="大阪")
    nxt, calls = recorder(c, [])
    await PolicyMiddleware(limit=0).process(c, nxt)
    assert calls == [True]


async def test_audit_masks_and_records_duration():
    c = ctx("book_trip", contact_email="hanako@example.com")
    nxt, _ = recorder(c, {"booking_id": "BK-9", "phone": "080-9999-0000"})
    start = last_id()
    await AuditMiddleware().process(c, nxt)
    events = [e for e in bus.history() if e["id"] > start]
    dumped = str([e["detail"] for e in events])
    assert "hanako@" not in dumped and "h***@example.com" in dumped
    assert "080-9999" not in dumped
    assert any("duration_ms" in e["detail"] for e in events)
    assert "監査ログ記録" in [e["title"] for e in events]


async def test_audit_reraises_errors():
    c = ctx("submit_travel_request")

    async def boom():
        raise ValueError("x")

    with pytest.raises(ValueError):
        await AuditMiddleware().process(c, boom)


async def test_post_booking_hook_fires_only_on_success():
    start = last_id()
    c = ctx("book_trip")
    nxt, _ = recorder(c, {"booking_id": "BK-1"})
    await PostBookingNotifyMiddleware().process(c, nxt)
    c2 = ctx("book_trip")
    nxt2, _ = recorder(c2, "ポリシー違反: ...")
    await PostBookingNotifyMiddleware().process(c2, nxt2)
    fired = [t for t in titles_since(start) if t.startswith("事後フック")]
    assert len(fired) == 1


def test_quote_total():
    assert tools.quote_total("FL-102", "HT-OSA-1", 2) == 24000 + 9800 * 2
    assert tools.quote_total("FL-101", None, 0) == 26000

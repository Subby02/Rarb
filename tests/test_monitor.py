import asyncio
import json

import pytest

import rarb.feeds
import rarb.monitor
from rarb.calc import Book
from rarb.config import Config
from rarb.directions import TO_BYBIT
from rarb.feeds import Feeds, LiveBook
from rarb.monitor import Monitor
from rarb.routes import Chain
from rarb.store import Store
from rarb.tracker import BELOW, BLOCKED, DATA_GAP

BIG = 1e9


def flat(price):
    return Book([(price, BIG)], [(price, BIG)])


def live(price):
    book = LiveBook()
    book.apply({"type": "snapshot", "data": {"b": [[str(price), "1e9"]], "a": []}})
    return book


@pytest.fixture
def m(tmp_path, monkeypatch):
    store = Store(tmp_path / "t.db")
    log = []
    monitor = Monitor(
        Config(), store, None,
        # 같은 일이 10만원(조합2)과 100만원(조합5)에서 함께 일어나므로 하나만 본다
        lambda e: e.episode.combo == 2
        and log.append((e.type, e.episode.direction, e.episode.end_reason)),
        lambda _: None, lambda _: None,
    )
    monitor.log = log
    monitor.now = 1000.0
    monkeypatch.setattr(rarb.monitor.time, "time", lambda: monitor.now)
    monitor.symbols = ["ABC"]
    monitor.bithumb_chains = {"ABC": (Chain("ETH", deposit=False, withdraw=True),)}
    monitor.update_routes()  # 빗썸 출금만 열려 있으면 된다
    monitor.feeds.bithumb = {"USDT": flat(1000), "ABC": flat(1000)}
    monitor.feeds.bybit = {"ABC": live(1.0)}
    yield monitor
    store.close()


def test_each_change_is_evaluated_once_per_crossing(m):
    for price in (1.0, 1.05, 1.06, 1.05, 1.0):
        m.feeds.bybit["ABC"] = live(price)
        m.evaluate(["ABC"])
    assert m.log == [("start", TO_BYBIT, None), ("end", TO_BYBIT, BELOW)]


def test_to_bithumb_is_skipped_without_key(m):
    m.feeds.bybit["ABC"] = live(0.5)  # 빗썸이 두 배 비싸다
    m.evaluate(["ABC"])
    assert m.log == []


def test_bybit_deposit_suspension_blocks_alarm(m):
    m.bybit_chains = {"ABC": (Chain("ETH", deposit=False, withdraw=True),)}
    m.update_routes()
    m.feeds.bybit["ABC"] = live(1.05)
    m.evaluate(["ABC"])
    assert [ep.kind for ep in m.tracker.active.values()] == [BLOCKED, BLOCKED]


def test_quiet_market_is_not_a_data_gap(m):
    m.feeds.bybit["ABC"] = live(1.05)
    for _ in range(200):  # 호가 변화 없이 200초
        m.beat()
        m.now += 1
    assert [x[0] for x in m.log] == ["start"]


def test_lost_feed_ends_as_data_gap(m):
    m.feeds.bybit["ABC"] = live(1.05)
    m.beat()
    del m.feeds.bybit["ABC"]
    m.now += 59
    m.beat()
    assert len(m.log) == 1
    m.now += 2
    m.beat()
    assert m.log[-1] == ("end", TO_BYBIT, DATA_GAP)


def test_usdt_change_re_evaluates_every_symbol(m):
    async def go():
        task = asyncio.create_task(m._evaluate_loop())
        m.feeds.bithumb["USDT"] = flat(1050)
        m._changed("USDT")
        await asyncio.sleep(0.01)
        task.cancel()

    asyncio.run(go())
    assert [x[0] for x in m.log] == ["start"]


def test_live_book_applies_deltas():
    book = LiveBook()
    book.apply({"type": "snapshot", "data": {"b": [["9", "1"], ["10", "2"]], "a": [["11", "3"]]}})
    book.apply({"type": "delta", "data": {"b": [["10", "0"], ["9.5", "4"]], "a": [["11", "5"]]}})
    assert book.book() == Book(bids=[(9.5, 4), (9, 1)], asks=[(11, 5)])
    book.apply({"type": "snapshot", "data": {"b": [["1", "1"]], "a": []}})
    assert book.book() == Book(bids=[(1, 1)], asks=[])


def test_reconnects_and_drops_stale_books(monkeypatch):
    snapshot = json.dumps({
        "topic": "orderbook.50.ABCUSDT", "type": "snapshot",
        "data": {"s": "ABCUSDT", "b": [["1", "1"]], "a": [["2", "1"]]},
    })
    connections, notices, seen = [], [], []

    class FakeSocket:
        def __init__(self, url, **_):
            connections.append(url)
            self.left = [snapshot]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        async def send(self, _):
            pass

        async def recv(self):
            if self.left:
                return self.left.pop()
            if len(connections) == 1:
                raise ConnectionResetError("끊김")
            await asyncio.sleep(60)

    monkeypatch.setattr(rarb.feeds, "connect", FakeSocket)
    feeds = Feeds(seen.append, notices.append)

    async def go():
        task = asyncio.create_task(feeds._keep("바이비트", feeds._bybit, ["ABC"], feeds.bybit))
        await asyncio.sleep(0.2)
        assert feeds.bybit == {}  # 끊긴 동안 오래된 호가를 쓰지 않는다
        await asyncio.sleep(1.0)
        assert "ABC" in feeds.bybit
        task.cancel()

    asyncio.run(go())
    assert seen == ["ABC", "ABC"] and len(notices) == 2


def test_shortcut_never_skips_a_real_opportunity(m):
    """건너뛰기 판단이 자세한 계산과 어긋나지 않는지 무작위 호가로 확인한다."""
    import random

    from rarb.calc import profit, unit_prices
    from rarb.directions import DIRECTIONS
    from rarb.routes import Route

    rng = random.Random(1)
    skipped = found = 0
    for _ in range(5000):
        def side(price, step):
            return [(price * (1 + step * i), rng.choice([5, 50, 5000])) for i in range(5)]

        base = rng.uniform(0.97, 1.05)
        bithumb = Book(side(1000, -0.002), side(1001, 0.002))
        bybit = LiveBook()
        bybit.apply({"type": "snapshot", "data": {
            "b": side(base, -0.002), "a": side(base * 1.001, 0.002),
        }})
        usdt = Book([(1000, BIG)], [(1001, BIG)])
        chains = tuple(
            Chain(str(i), True, True, fee=rng.choice([0, 1]), fee_rate=rng.choice([0, 0.01]),
                  min_withdraw=rng.choice([0, 99]))
            for i in range(rng.randint(0, 3))
        )
        route = Route(True, chains, guessed=rng.random() < 0.5)
        for direction in DIRECTIONS:
            p = profit(direction, 100_000, bithumb, bybit.book(), usdt, m.cfg, route)
            reached = p is not None and p.net_pct >= m.cfg.threshold_pct
            prices = unit_prices(direction, bithumb, bybit.best(), usdt, m.cfg)
            if m._hopeless(prices, route, 100_000):
                skipped += 1
                assert not reached
            found += reached
    assert skipped > 1000 and found > 100

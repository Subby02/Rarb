import math
import random
import sqlite3

import pytest

import rarb.__main__ as cli
from rarb.calc import Book, Profit, profit
from rarb.causes import BITHUMB, BOTH, BYBIT, OTHER, Moves, Prices, describe, group, moves
from rarb.config import Config
from rarb.directions import DIRECTIONS, TO_BITHUMB, TO_BYBIT
from rarb.routes import Chain, Route
from rarb.store import Store
from rarb.tracker import ALERT, BELOW, STOPPED, THIN, Observation, Tracker


@pytest.mark.parametrize("m, text, kind", [
    (Moves(1.0, 0, 0, 0), "빗썸 상승", BITHUMB),
    (Moves(0, -1.0, 0, 0), "바이비트 하락", BYBIT),
    (Moves(0.5, -0.5, 0, 0), "빗썸 상승 + 바이비트 하락", BOTH),
    # 한쪽 몫이 작으면 큰 쪽만
    (Moves(1.0, -0.1, 0, 0), "빗썸 상승", BITHUMB),
    # 둘 다 올랐지만 빗썸이 더 오른 경우와, 둘 다 내렸지만 바이비트가 더 내린 경우
    (Moves(3.0, 2.0, 0, 0), "빗썸 상승", BITHUMB),
    (Moves(-2.0, -3.0, 0, 0), "바이비트 하락", BYBIT),
    (Moves(0, 0, -1.0, 0), "USDT 하락", OTHER),
    (Moves(0, 0, 0, -1.0), "출금 수수료 증가", OTHER),
    (Moves(0.5, 0, -0.5, 0), "빗썸 상승 + USDT 하락", BITHUMB),
])
def test_to_bybit(m, text, kind):
    assert (describe(TO_BYBIT, m), group(TO_BYBIT, m)) == (text, kind)


@pytest.mark.parametrize("m, text, kind", [
    (Moves(-1.0, 0, 0, 0), "빗썸 하락", BITHUMB),
    (Moves(0, 1.0, 0, 0), "바이비트 상승", BYBIT),
    (Moves(-0.5, 0.5, 0, 0), "빗썸 하락 + 바이비트 상승", BOTH),
    (Moves(0, 0, 1.0, 0), "USDT 상승", OTHER),
])
def test_to_bithumb(m, text, kind):
    assert (describe(TO_BITHUMB, m), group(TO_BITHUMB, m)) == (text, kind)


def test_prices_explain_the_whole_profit():
    """네 가격의 변동을 합치면 순수익의 변동과 정확히 같아야 원인을 빠뜨리지 않는다."""
    rng = random.Random(2)
    cfg = Config()
    route = Route(True, (Chain("X", True, True, fee=0.5, fee_rate=0.002),))

    def book(price):
        return Book(
            [(price * (1 - 0.001 * i), rng.uniform(20, 60) * 1000 / price) for i in range(9)],
            [(price * (1 + 0.001 * i), rng.uniform(20, 60) * 1000 / price) for i in range(1, 9)],
        )

    checked = 0
    for direction in DIRECTIONS:
        for _ in range(300):
            # 가격 단위가 달라도 각 단계에서 10만원어치 이상이 있도록 수량을 맞춘다
            a, b = (
                profit(
                    direction, 100_000, book(1000 * rng.uniform(0.97, 1.03)),
                    Book(*(
                        [(p, q * 1000) for p, q in side]
                        for side in vars(book(1000 * rng.uniform(0.97, 1.03))).values()
                    )),
                    Book(*(
                        [(p, q * 1000) for p, q in side]
                        for side in vars(book(1.0 * rng.uniform(0.99, 1.01))).values()
                    )), cfg, route,
                )
                for _ in range(2)
            )
            if a is None or b is None:
                continue
            m = [math.log1p(x / 100) for x in moves(a.prices, b.prices)]
            signs = (-1, 1, 1, 1) if direction == TO_BYBIT else (1, -1, -1, 1)
            change = math.log((100 + b.net_pct) / (100 + a.net_pct))
            assert sum(s * x for s, x in zip(signs, m)) == pytest.approx(change, abs=1e-12)
            checked += 1
            if change < 0:
                assert describe(direction, moves(a.prices, b.prices))
    assert checked > 300


def play(store, series, symbol="ABC", combo=2):
    """series: (시각, 순수익, 빗썸 가격, 바이비트 가격). 끝난 건의 목록을 돌려준다."""
    t = Tracker(0.5, 0.5, 1000, 30)
    ended = []
    for ts, net, bithumb, bybit in series:
        p = None if net is None else Profit(net, net, Prices(bithumb, bybit, 1500, 1))
        events = t.update(Observation(symbol, TO_BYBIT, p, True, ts, True, combo))
        store.save(list({
            id(e): e for e in [x.episode for x in events] + list(t.active.values())
        }.values()))
        ended += [x.episode for x in events if x.type == "end"]
    return ended


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    yield s
    s.close()


def test_compares_with_the_best_moment_not_the_start(store):
    (ep,) = play(store, [
        (0, 0, 100, 100), (10, 1, 100, 101), (20, 3, 100, 103), (30, 2, 101, 103), (40, 0, 103, 103),
    ])
    assert ep.end_reason == BELOW
    assert ep.moves == pytest.approx((3, 0, 0, 0))
    assert store.episodes("ABC", 0.5, 0)[0].moves == pytest.approx((3, 0, 0, 0))


def test_no_cause_unless_it_dropped_below(store):
    (ep,) = play(store, [(0, 1, 100, 101), (10, None, 0, 0)])
    assert ep.end_reason == THIN and ep.moves is None
    t = Tracker(0.5, 0.5, 1000, 30)
    t.update(Observation("ABC", TO_BYBIT, Profit(1, 1, Prices(1, 1, 1, 1)), True, 0))
    (event,) = t.stop()
    assert event.episode.end_reason == STOPPED and event.episode.moves is None


def test_stats_have_medians_and_causes(store, capsys, monkeypatch):
    monkeypatch.setattr(cli.time, "time", lambda: 5000.0)
    # 10초(1%), 20초(2%), 300초(6%). 끝까지 못 본 건은 유지 시간의 중간값에서 빠진다
    play(store, [
        (0, 0, 100, 100), (10, 1, 100, 101), (20, 0, 101, 101),
        (30, 2, 100, 102), (50, 0, 102, 102),
        (100, 6, 100, 106), (400, 0, 103, 103), (500, 4, 100, 104),
    ])
    play(store, [(0, 0, 100, 100), (10, 9, 100, 109), (50, 0, 100, 100)], symbol="XYZ")
    (abc,) = [s for s in store.stats(0.5, 0, (ALERT,), 2) if s.symbol == "ABC"]
    assert (abc.avg_seconds, abc.median_seconds, abc.median_net) == (110, 20, 3)
    assert abc.causes == (2, 0, 1, 0)  # 빗썸, 바이비트, 둘 다, 그 외
    total = store.totals(0.5, 0, (ALERT,))[2]
    # 종목별 중간값이 아니라 모든 건(10, 20, 40, 300)의 중간값이다
    assert (total.symbols, total.count, total.median_seconds) == (2, 5, 30)
    assert total.causes == (2, 1, 1, 0)

    cli.stats(Config(), store, 7, False)
    out = capsys.readouterr().out
    assert "2 (50%)" in out and "빗썸 67%" in out
    cli.symbol_stats(Config(), store, "ABC", 7, False)
    out = capsys.readouterr().out
    assert "빗썸 상승 + 바이비트 하락" in out and "진행 중" in out


def test_old_db_without_causes(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli.time, "time", lambda: 5000.0)
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE episodes (id INTEGER PRIMARY KEY, symbol TEXT, direction TEXT, kind TEXT, "
        "threshold_pct REAL, started_at REAL, last_seen REAL, partial_start INTEGER, start_net REAL, "
        "last_net REAL, peak_net REAL, sum_net REAL, samples INTEGER, ended_at REAL, "
        "end_reason TEXT, combo INTEGER)"
    )
    db.execute(
        "INSERT INTO episodes VALUES (1, 'ABC', ?, ?, 0.5, 100, 160, 0, 1, 1, 2, 3, 2, 160, ?, 2)",
        (TO_BYBIT, ALERT, BELOW),
    )
    db.commit()
    db.close()
    store = Store(path)
    (s,) = store.stats(0.5, 0, (ALERT,), 2)
    assert (s.count, s.median_seconds, s.median_net, s.causes) == (1, 60, 1.5, (0, 0, 0, 0))
    cli.stats(Config(), store, 7, False)
    cli.symbol_stats(Config(), store, "ABC", 7, False)
    assert BELOW in capsys.readouterr().out
    store.close()


def test_stats_without_records(store, capsys):
    assert cli.stats(Config(), store, 7, False) == 0
    assert "조합6" in capsys.readouterr().out

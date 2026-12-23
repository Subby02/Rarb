import sqlite3

import rarb.__main__ as cli
from rarb.calc import Book, Profit
from rarb.config import Config
from rarb.directions import TO_BITHUMB, TO_BYBIT
from rarb.exchanges import Loan
from rarb.feeds import LiveBook
from rarb.monitor import Monitor
from rarb.routes import Chain
from rarb.store import Store
from rarb.tracker import ALERT, Observation, Tracker


def test_combo_depends_on_direction_and_margin():
    m = Monitor(Config(), None, None, None, None, None)
    m.loans = {"CC": Loan(0.01, 1)}
    assert m.targets("CC", TO_BYBIT) == [(3, 100_000), (6, 1_000_000)]
    assert m.targets("DBR", TO_BYBIT) == [(2, 100_000), (5, 1_000_000)]
    assert m.targets("CC", TO_BITHUMB) == []  # 출금 수수료를 모르면 수집하지 않는다
    m.bybit_chains = {}
    assert m.targets("CC", TO_BITHUMB) == [(1, 100_000), (4, 1_000_000)]


def test_amounts_are_tracked_separately(tmp_path):
    """10만원은 좋은 호가로 다 채우지만 100만원은 나쁜 호가까지 내려간다."""
    store = Store(tmp_path / "t.db")
    started = []
    m = Monitor(
        Config(), store, None,
        lambda e: started.append((e.type, e.episode.combo)), None, None,
    )
    m.symbols = ["CC"]
    m.bithumb_chains = {"CC": (Chain("CC", True, True),)}
    m.update_routes()
    flat = Book([(1000, 1e9)], [(1000, 1e9)])
    m.feeds.bithumb = {"USDT": flat, "CC": flat}
    book = LiveBook()
    book.apply({"type": "snapshot", "data": {"b": [["1.05", "150"], ["0.9", "1e9"]], "a": []}})
    m.feeds.bybit = {"CC": book}
    m.evaluate(["CC"])
    m.evaluate(["CC"])
    assert started == [("start", 2)]
    m.loans = {"CC": Loan(0.01, 1)}
    m.update_routes()
    m.evaluate(["CC"])
    assert started == [("start", 2), ("start", 3)]
    store.close()


def record(store, symbol, combo, seconds):
    t = Tracker(0.5, 0.5, 60, 30)
    for ts, net in ((0, 0), (10, 1), (10 + seconds, 0)):
        for e in t.update(Observation(symbol, TO_BYBIT, Profit(net, net), True, ts, True, combo)):
            store.save([e.episode])


def test_stats_are_split_by_combo(tmp_path, capsys, monkeypatch):
    store = Store(tmp_path / "t.db")
    record(store, "DBR", 2, 5)
    record(store, "CC", 3, 20)
    record(store, "CC", 3, 40)
    record(store, "OLD", None, 7)
    assert [s.symbol for s in store.stats(0.5, 0, (ALERT,), 2)] == ["DBR"]
    (cc,) = store.stats(0.5, 0, (ALERT,), 3)
    assert (cc.count, cc.avg_seconds) == (2, 30)

    monkeypatch.setattr(cli.time, "time", lambda: 100.0)
    cli.stats(Config(), store, 7, False)
    out = capsys.readouterr().out
    assert "OLD" not in out
    row, causes = [line.split() for line in out.splitlines() if line.startswith("조합3")]
    # 종목, 횟수, 미완결, 유지(평균, 중간, 최장, 총), 순수익(평균, 중간, 최고), 1/5/10분 이상
    assert row == [
        "조합3", "1", "2", "0", "30초", "30초", "40초", "1분", "0초",
        "+1.00%", "+1.00%", "+1.00%", "0", "0", "0",
    ]
    assert causes == ["조합3", TO_BYBIT, "10만원", "마진", "가능", "종목", "-", "-", "-", "-"]
    store.close()


def test_old_database_is_upgraded(tmp_path):
    path = tmp_path / "old.db"
    store = Store(path)
    record(store, "CC", None, 5)
    store.close()
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE episodes DROP COLUMN combo")
    db.commit()
    db.close()

    store = Store(path)
    assert store.stats(0.5, 0, (ALERT,), 3) == [] and store.thresholds() == []
    record(store, "CC", 3, 5)
    assert store.stats(0.5, 0, (ALERT,), 3)[0].count == 1
    store.close()

import pytest

from rarb.calc import Profit
from rarb.directions import TO_BITHUMB
from rarb.store import AlreadyRunning, Store
from rarb.tracker import ALERT, Observation, Tracker


def play(store, series):
    t = Tracker(0.5, 0.5, 60, 30)
    for ts, net in series:
        events = t.update(Observation("ABC", TO_BITHUMB, Profit(net, net), True, ts, True, 1))
        store.save(list({id(e): e for e in [x.episode for x in events] + list(t.active.values())}.values()))


def test_stats_separate_partial_episodes(tmp_path):
    store = Store(tmp_path / "t.db")
    # 처음부터 넘어 있던 20초(미완결), 온전히 본 10초
    play(store, [(0, 1), (20, 0), (30, 2), (40, 0)])
    (s,) = store.stats(0.5, 0, (ALERT,), 1)
    assert (s.count, s.partial, s.avg_seconds, s.max_seconds, s.total_seconds) == (2, 1, 10, 20, 30)
    assert s.peak_net == 2
    assert store.stats(1.0, 0, (ALERT,), 1) == []
    store.close()


def test_crash_leftovers_close_at_last_seen(tmp_path):
    path = tmp_path / "t.db"
    store = Store(path)
    play(store, [(0, 0), (10, 1), (15, 1)])
    store.close()

    store = Store(path)
    assert store.begin_watch() == 1
    assert store.stats(0.5, 0, (ALERT,), 1)[0].total_seconds == 5
    store.close()


def test_only_one_watch_per_db(tmp_path):
    a, b = Store(tmp_path / "t.db"), Store(tmp_path / "t.db")
    a.begin_watch()
    with pytest.raises(AlreadyRunning):
        b.begin_watch()
    a.close()
    b.begin_watch()
    b.close()

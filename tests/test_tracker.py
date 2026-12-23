from rarb.calc import Profit
from rarb.directions import TO_BITHUMB, TO_BYBIT
from rarb.tracker import (
    ALERT, BELOW, BLOCKED, DATA_GAP, STOPPED, SUSPECT, THIN, WALLET_CLOSED, WALLET_REOPENED,
    Observation, Tracker,
)


def make(margin=0.0):
    return Tracker(threshold_pct=0.5, exit_pct=0.5 - margin, max_gap=60, suspect_gross_pct=30)


def feed(tracker, ts, net, wallet=True, direction=TO_BITHUMB, gross=None):
    p = None if net is None else Profit(net, net + 1.18 if gross is None else gross)
    return tracker.update(Observation("ABC", direction, p, wallet, ts))


def test_one_start_and_one_end_alarm():
    t = make()
    events = []
    for ts, net in [(0, 0.1), (2, 0.6), (4, 0.9), (6, 0.7), (8, 0.5), (10, 0.4), (12, 0.3)]:
        events += feed(t, ts, net)
    assert [e.type for e in events] == ["start", "end"]
    ep = events[1].episode
    assert (ep.started_at, ep.ended_at, ep.duration) == (2, 10, 8)
    assert ep.end_reason == BELOW and ep.kind == ALERT
    assert ep.peak_net == 0.9 and abs(ep.avg_net - 0.675) < 1e-9
    assert not ep.partial


def test_alarms_again_after_dropping():
    t = make()
    types = [e.type for ts, net in enumerate([0, 1, 0, 1]) for e in feed(t, ts, net)]
    assert types == ["start", "end", "start"]


def test_directions_are_independent():
    t = make()
    feed(t, 0, 1, direction=TO_BITHUMB)
    assert [e.type for e in feed(t, 0, 1, direction=TO_BYBIT)] == ["start"]
    assert len(t.active) == 2


def test_already_open_at_first_sight_is_partial():
    t = make()
    assert feed(t, 0, 1)[0].episode.partial


def test_exit_margin_suppresses_flapping():
    t = make(margin=0.2)
    feed(t, 0, 0)
    events = [e for ts, net in enumerate([0.5, 0.45, 0.5, 0.35, 0.29], 1) for e in feed(t, ts, net)]
    assert [e.type for e in events] == ["start", "end"]
    assert events[1].episode.ended_at == 5


def test_wallet_closing_and_reopening_switches_kind():
    t = make()
    feed(t, 0, 0)
    feed(t, 2, 1)
    end, start = feed(t, 4, 1, wallet=False)
    assert end.episode.kind == ALERT and end.episode.end_reason == WALLET_CLOSED
    assert start.episode.kind == BLOCKED and not start.episode.partial_start
    assert feed(t, 6, 1, wallet=False) == []
    end, start = feed(t, 8, 1)
    assert end.episode.end_reason == WALLET_REOPENED and start.episode.kind == ALERT


def test_no_new_alarm_inside_margin_when_wallet_reopens():
    t = make(margin=0.2)
    feed(t, 0, 1, wallet=False)
    assert [e.type for e in feed(t, 2, 0.4)] == ["end"]


def test_huge_gap_between_prices_is_suspect():
    t = make()
    assert feed(t, 0, 250, gross=260)[0].episode.kind == SUSPECT


def test_thin_book_ends_episode():
    t = make()
    feed(t, 0, 1)
    assert feed(t, 2, None)[0].episode.end_reason == THIN


def test_short_outage_keeps_episode():
    t = make()
    feed(t, 0, 1)
    assert t.expire(60) == []
    assert feed(t, 60, 1) == []


def test_long_outage_closes_at_last_seen():
    t = make()
    feed(t, 0, 1)
    feed(t, 10, 1)
    (event,) = t.expire(71)
    assert event.episode.end_reason == DATA_GAP and event.episode.ended_at == 10


def test_gap_is_not_counted_when_data_returns_first():
    t = make()
    feed(t, 0, 1)
    end, start = feed(t, 3600, 1)
    assert end.episode.end_reason == DATA_GAP and end.episode.duration == 0
    assert start.episode.started_at == 3600 and start.episode.partial_start


def test_stop_closes_everything():
    t = make()
    feed(t, 0, 1)
    feed(t, 5, 1)
    (event,) = t.stop()
    assert event.episode.end_reason == STOPPED and event.episode.duration == 5
    assert event.episode.partial and not t.active

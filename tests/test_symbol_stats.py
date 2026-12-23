import rarb.__main__ as cli
from rarb.calc import Profit
from rarb.config import Config
from rarb.directions import TO_BYBIT
from rarb.store import Store
from rarb.tracker import Observation, Tracker


def play(store, symbol, combo, series, wallet=True):
    t = Tracker(0.5, 0.5, 1000, 30)
    for ts, net in series:
        events = t.update(Observation(symbol, TO_BYBIT, Profit(net, net), wallet, ts, True, combo))
        store.save([e.episode for e in events] or list(t.active.values()))


def test_one_symbol(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli.time, "time", lambda: 5000.0)
    store = Store(tmp_path / "t.db")
    # 조합2: 온전한 30초와 400초, 조합5: 아직 진행 중
    play(store, "CC", 2, [(0, 0), (10, 1), (40, 0), (100, 2), (300, 4), (500, 0)])
    play(store, "CC", 5, [(0, 0), (100, 1), (170, 1)])
    play(store, "DBR", 2, [(0, 0), (10, 9), (20, 0)])
    play(store, "WAVES", 2, [(0, 0), (10, 9), (20, 0)], wallet=False)

    cli.symbol_stats(Config(), store, "CC", 7, False)
    out = capsys.readouterr().out
    summary = {}
    for line in out.splitlines():
        if line.startswith("조합"):
            summary.setdefault(line.split()[0], line.split())  # 첫 번째 표
    # 횟수, 미완결, 평균과 중간 3분 35초, 최장 6분 40초, 총 7분 10초,
    # 평균 (1+2+4)/3, 건별 평균 1과 3의 중간, 최고, 1/5/10분 이상
    assert summary["조합2"][1:] == [
        "2", "0", "3분", "35초", "3분", "35초", "6분", "40초", "7분", "10초",
        "+2.33%", "+2.00%", "+4.00%", "1", "1", "0",
    ]
    assert summary["조합5"][1:5] == ["1", "1", "-", "-"]
    assert "진행 중" in out and "+9.00%" not in out

    # 전체 표의 종목 줄과 조합 줄도 같은 값을 보여야 한다
    cli.stats(Config(), store, 7, False)
    lines = [line.split() for line in capsys.readouterr().out.splitlines()]
    (cc,) = [x for x in lines if x[:3] == ["CC", "2", "0"]]
    assert cc[3:] == [*summary["조합2"][3:], "-"]  # 가격을 남기지 않아 원인은 비어 있다
    # 조합2 = CC 2건 + DBR 1건(10초, 9%): 평균 순수익 (1+2+4+9)/4, 건별 평균 1, 3, 9의 중간
    combo2 = next(x for x in lines if x and x[0] == "조합2")
    assert combo2[-6:] == ["+4.00%", "+3.00%", "+9.00%", "1", "1", "0"]

    cli.symbol_stats(Config(), store, "WAVES", 7, False)
    out = capsys.readouterr().out
    assert "알람 기록이 없습니다" in out and "1건 있습니다. --all" in out
    cli.symbol_stats(Config(), store, "WAVES", 7, True)
    assert "입출금 중단" in capsys.readouterr().out
    store.close()

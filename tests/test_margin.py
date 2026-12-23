import asyncio

from rarb.config import Config
from rarb.directions import TO_BYBIT
from rarb.exchanges import Exchanges, Loan
from rarb.monitor import Monitor


def coin(name, borrowable=True):
    return {
        "currency": name, "borrowable": borrowable,
        "hourlyBorrowRate": "0.0001" if borrowable else "", "maxBorrowingAmount": "500",
    }


def spot(name, margin):
    return {"baseCoin": name, "quoteCoin": "USDT", "status": "Trading", "marginTrading": margin}


class FakeExchanges(Exchanges):
    async def _get(self, url, **params):
        if url.endswith("/v1/market/all"):
            return [{"market": f"KRW-{s}"} for s in ("OK", "NOLOAN", "NOMARGIN", "UNKNOWN", "SKIP")]
        if url.endswith("/instruments-info"):
            rows = [spot("OK", "utaOnly"), spot("NOLOAN", "utaOnly"), spot("NOMARGIN", "none"),
                    spot("UNKNOWN", "utaOnly"), spot("SKIP", "utaOnly")]
            return {"retCode": 0, "result": {"list": rows}}
        if url.endswith("/spot-margin-trade/data"):
            rows = [coin("OK"), coin("NOLOAN", False), coin("NOMARGIN"), coin("SKIP")]
            return {"retCode": 0, "result": {"vipCoinList": [{"list": rows}]}}
        if url.endswith("/fee/inout/ALL"):
            return []
        return {"status": "0000", "data": []}


def test_loans_need_both_borrowing_and_margin_trading():
    loans = asyncio.run(FakeExchanges().margin_loans())
    assert set(loans) == {"OK", "SKIP"}
    assert loans["OK"] == Loan(hourly_pct=0.01, max_qty=500)


def test_all_symbols_are_watched_and_loans_loaded():
    async def go():
        monitor = Monitor(Config(exclude=("SKIP",)), None, FakeExchanges(), None, None, print)
        task = asyncio.create_task(monitor._refresh_loop())
        await asyncio.sleep(0.05)
        task.cancel()
        return monitor

    monitor = asyncio.run(go())
    assert monitor.symbols == ["NOLOAN", "NOMARGIN", "OK", "UNKNOWN"]
    assert [n for n, _ in monitor.targets("OK", TO_BYBIT)] == [3, 6]
    assert [n for n, _ in monitor.targets("NOMARGIN", TO_BYBIT)] == [2, 5]

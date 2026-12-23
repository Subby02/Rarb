import pytest

from rarb.calc import Book, buy, profit, sell
from rarb.config import Config
from rarb.directions import TO_BITHUMB, TO_BYBIT

BIG = 1e12
NO_FEE = Config(bithumb_fee_pct=0, bybit_fee_pct=0)


def flat(bid, ask):
    return Book(bids=[(bid, BIG)], asks=[(ask, BIG)])


def test_buy_walks_levels():
    # 100*1 + 110*2 = 320, 남은 80은 200에 체결
    assert buy([(100, 1), (110, 2), (200, 5)], 400) == pytest.approx(3.4)


def test_sell_walks_levels():
    assert sell([(100, 1), (90, 2)], 2) == pytest.approx(190)


def test_exact_depth_fills():
    assert buy([(100, 1)], 100) == pytest.approx(1)
    assert sell([(100, 1)], 1) == pytest.approx(100)


def test_not_enough_depth():
    assert buy([(100, 1)], 101) is None
    assert sell([(100, 1)], 1.1) is None
    assert buy([], 1) is None


def test_to_bithumb_by_hand():
    # 10만원 → 1000원에 100 USDT → 2달러에 50개 → 2100원에 매도 = 105,000원
    p = profit(TO_BITHUMB, 100_000, flat(2100, 9999), flat(1, 2), flat(999, 1000), NO_FEE)
    assert p.net_pct == pytest.approx(5)
    assert p.gross_pct == pytest.approx(5)


def test_to_bybit_by_hand():
    # 10만원 → 2000원에 50개 → 2.2달러에 매도 = 110 USDT → 990원 = 108,900원
    p = profit(TO_BYBIT, 100_000, flat(1, 2000), flat(2.2, 9), flat(990, 1000), NO_FEE)
    assert p.net_pct == pytest.approx(8.9)


@pytest.mark.parametrize("extra", [0, 1])
@pytest.mark.parametrize("direction", [TO_BYBIT, TO_BITHUMB])
def test_fees_when_prices_are_equal(direction, extra):
    cfg = Config(extra_cost_pct=extra)  # 빗썸 0.04% 두 번, 바이비트 0.1% 한 번
    p = profit(direction, 100_000, flat(1000, 1000), flat(1, 1), flat(1000, 1000), cfg)
    assert p.gross_pct == pytest.approx(0)
    assert p.net_pct == pytest.approx((0.9996 * 0.999 * 0.9996 - 1) * 100 - extra)


def test_profit_none_when_book_is_thin():
    thin = Book(bids=[(1, 1)], asks=[(1, 1)])
    assert profit(TO_BITHUMB, 100_000, flat(1000, 1000), thin, flat(1000, 1000), NO_FEE) is None

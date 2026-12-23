"""체결 평균가와 순수익률 계산. 호가는 (가격, 수량) 목록이며 유리한 가격부터 정렬돼 있다."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .causes import Prices
from .config import Config
from .directions import TO_BITHUMB
from .routes import NO_FEE, Route, received

Levels = Sequence[tuple[float, float]]


@dataclass(frozen=True)
class Book:
    bids: Levels
    asks: Levels


@dataclass(frozen=True)
class Profit:
    net_pct: float  # 매매 수수료와 입출금 수수료를 모두 뺀 값
    gross_pct: float  # 수수료를 빼기 전 값
    prices: Prices | None = None  # 끝난 원인을 가릴 때 쓴다


def buy(asks: Levels, money: float) -> float | None:
    """money만큼 매수했을 때 받는 수량. 호가 잔량이 부족하면 None."""
    qty = 0.0
    for price, size in asks:
        cost = price * size
        if cost >= money:
            return qty + money / price
        qty += size
        money -= cost
    return None


def sell(bids: Levels, qty: float) -> float | None:
    """qty만큼 매도했을 때 받는 금액. 호가 잔량이 부족하면 None."""
    money = 0.0
    for price, size in bids:
        if size >= qty:
            return money + qty * price
        money += size * price
        qty -= size
    return None


def _amounts(
    direction: str, krw: float, bithumb: Book, bybit: Book, usdt: Book,
    bithumb_fee: float, bybit_fee: float, route: Route,
) -> list[float] | None:
    """투입 원화부터 최종 원화까지 각 단계의 수량. 채울 수 없으면 None."""
    if direction == TO_BITHUMB:
        steps = [
            lambda x: _after(buy(usdt.asks, x), bithumb_fee),
            lambda x: _after(buy(bybit.asks, x), bybit_fee),
            lambda x: received(x, route),
            lambda x: _after(sell(bithumb.bids, x), bithumb_fee),
        ]
    else:
        steps = [
            lambda x: _after(buy(bithumb.asks, x), bithumb_fee),
            lambda x: received(x, route),
            lambda x: _after(sell(bybit.bids, x), bybit_fee),
            lambda x: _after(sell(usdt.bids, x), bithumb_fee),
        ]
    amounts = [krw]
    for step in steps:
        amount = step(amounts[-1])
        if amount is None:
            return None
        amounts.append(amount)
    return amounts


def _prices(direction: str, amounts: list[float]) -> Prices:
    krw, a, b, c, final = amounts
    if direction == TO_BITHUMB:
        return Prices(bithumb=final / c, bybit=a / b, usdt=krw / a, arrived=c / b)
    return Prices(bithumb=krw / a, bybit=c / b, usdt=final / c, arrived=b / a)


def _after(amount: float | None, fee: float) -> float | None:
    return None if amount is None else amount * (1 - fee)


def unit_prices(
    direction: str, bithumb: Book, bybit_best: tuple[float, float], usdt: Book, cfg: Config
) -> tuple[float, float] | None:
    """최우선 호가로 코인 1개를 (사는 데 드는 원화, 팔아서 받는 원화). 매매 수수료를 포함한다.

    실제 체결가는 이보다 좋을 수 없으므로, 이 값으로도 안 되는 종목은 자세히 계산할 필요가 없다.
    """
    keep_bithumb, keep_bybit = 1 - cfg.bithumb_fee_pct / 100, 1 - cfg.bybit_fee_pct / 100
    bid, ask = bybit_best
    if direction == TO_BITHUMB:
        if not usdt.asks or not bithumb.bids:
            return None
        return (
            usdt.asks[0][0] * ask / (keep_bithumb * keep_bybit),
            bithumb.bids[0][0] * keep_bithumb,
        )
    if not usdt.bids or not bithumb.asks:
        return None
    return (
        bithumb.asks[0][0] / keep_bithumb,
        bid * keep_bybit * usdt.bids[0][0] * keep_bithumb,
    )


def profit(
    direction: str, krw: float, bithumb: Book, bybit: Book, usdt: Book, cfg: Config,
    route: Route = NO_FEE,
) -> Profit | None:
    """krw로 한 번 거래했을 때의 수익률. 거래 금액을 채울 호가가 없거나 최소 출금 수량에 못 미치면 None.

    route는 코인을 옮길 네트워크. 생략하면 출금 수수료를 빼지 않는다.
    """
    gross = _amounts(direction, krw, bithumb, bybit, usdt, 0, 0, NO_FEE)
    after_fee = _amounts(
        direction, krw, bithumb, bybit, usdt,
        cfg.bithumb_fee_pct / 100, cfg.bybit_fee_pct / 100, route,
    )
    if gross is None or after_fee is None:
        return None
    return Profit(
        net_pct=(after_fee[-1] / krw - 1) * 100 - cfg.extra_cost_pct,
        gross_pct=(gross[-1] / krw - 1) * 100,
        prices=_prices(direction, after_fee),
    )

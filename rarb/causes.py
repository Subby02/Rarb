"""기회가 끝난 원인. 순수익이 가장 높았던 순간과 끝난 순간의 가격을 비교해 어느 쪽이 차이를 좁혔는지 가린다."""

from __future__ import annotations

from math import log1p
from typing import NamedTuple

from .directions import TO_BYBIT

SHARE = 0.25  # 순수익을 깎은 몫이 이 비율 이상이면 원인으로 본다. 요소가 넷이라 항상 하나는 넘는다

# 통계에서 묶는 구분. 두 거래소의 코인 가격을 먼저 보고, 둘 다 아니면 그 외(USDT, 출금 수수료)
BITHUMB, BYBIT, BOTH, OTHER = "빗썸", "바이비트", "둘 다", "그 외"
GROUPS = (BITHUMB, BYBIT, BOTH, OTHER)


class Prices(NamedTuple):
    """거래 금액만큼 체결했을 때의 평균가."""

    bithumb: float
    bybit: float
    usdt: float
    arrived: float  # 출금 수수료를 빼고 도착하는 비율


class Moves(NamedTuple):
    """최고점에서 종료까지의 변동 (%)."""

    bithumb: float
    bybit: float
    usdt: float
    arrived: float


def moves(peak: Prices, end: Prices) -> Moves:
    return Moves(*((after / before - 1) * 100 for before, after in zip(peak, end)))


def _found(direction: str, m: Moves) -> list[bool]:
    # 사는 쪽은 오르면, 파는 쪽은 내리면 손해다. 로그로 바꾸면 각 요소의 몫을 그대로 더할 수 있다.
    buying = (True, False, False, False) if direction == TO_BYBIT else (False, True, True, False)
    harm = [log1p(pct / 100) * (1 if b else -1) for pct, b in zip(m, buying)]
    total = sum(h for h in harm if h > 0)
    return [h > 0 and h >= SHARE * total for h in harm]


def describe(direction: str, m: Moves) -> str:
    names = (
        ("빗썸 상승", "바이비트 하락", "USDT 하락", "출금 수수료 증가") if direction == TO_BYBIT
        else ("빗썸 하락", "바이비트 상승", "USDT 상승", "출금 수수료 증가")
    )
    return " + ".join(name for name, hit in zip(names, _found(direction, m)) if hit)


def group(direction: str, m: Moves) -> str:
    bithumb, bybit, *_ = _found(direction, m)
    if bithumb and bybit:
        return BOTH
    return BITHUMB if bithumb else BYBIT if bybit else OTHER

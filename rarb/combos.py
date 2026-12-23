"""수집할 조합의 정의. 번호가 기록에 남으므로 기존 번호의 뜻은 바꾸지 않는다."""

from __future__ import annotations

from dataclasses import dataclass

from .directions import TO_BITHUMB, TO_BYBIT


def fmt_krw(krw: float) -> str:
    return f"{krw / 10_000:,.0f}만원"


@dataclass(frozen=True)
class Combo:
    direction: str
    krw: float
    margin: bool | None  # 바이비트에서 빌려 매도할 수 있는지. None이면 가리지 않는다

    @property
    def target(self) -> str:
        return {None: "전체 종목", False: "마진 불가 종목", True: "마진 가능 종목"}[self.margin]

    @property
    def name(self) -> str:
        return f"{self.direction}, {fmt_krw(self.krw)}, {self.target}"


COMBOS = {
    1: Combo(TO_BITHUMB, 100_000, None),
    2: Combo(TO_BYBIT, 100_000, False),
    3: Combo(TO_BYBIT, 100_000, True),
    4: Combo(TO_BITHUMB, 1_000_000, None),
    5: Combo(TO_BYBIT, 1_000_000, False),
    6: Combo(TO_BYBIT, 1_000_000, True),
}
AMOUNTS = sorted({c.krw for c in COMBOS.values()})

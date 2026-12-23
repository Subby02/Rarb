"""코인을 옮길 네트워크 찾기. 두 거래소가 함께 지원하는 네트워크만 쓸 수 있다."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from .directions import TO_BITHUMB

# 빗썸 네트워크 코드 → 바이비트 코드. 여기 없는 코드는 양쪽이 같다고 보고 비교한다.
ALIASES = {
    "ETH": ("ETH",), "SOL": ("SOL",), "BSC": ("BSC",), "TRX": ("TRX",), "SUI": ("SUI",),
    "BASE_ETH": ("BASE",), "ARB_ETH": ("ARBI",), "OP_ETH": ("OP",), "ZK_ETH": ("ZKV2",),
    "SCROLL_ETH": ("SCROLL",), "AVAX": ("CAVAX",), "APT": ("APTOS",), "0G": ("ZEROGRAVITY",),
    "CHZ": ("CHILIZ",), "POL": ("MATIC", "POL"), "MON": ("MONAD",), "S": ("SONIC",),
    "KAIA": ("KLAY", "KAIA"),
    "HYPE": ("HYPEREVM",),  # 빗썸의 HYPE는 HyperCore가 아니라 HyperEVM
}
_KNOWN_BYBIT = {name for names in ALIASES.values() for name in names}
_GENERIC = {"network", "mainnet", "chain", "protocol"}


def _plain(name: str) -> str:
    """'NEAR Protocol'과 'Near'처럼 표기만 다른 이름을 같게 만든다."""
    words = re.findall(r"[^\W_]+", name.casefold())
    return "".join(w for w in words if w not in _GENERIC) or "".join(words)


def _same(bithumb: Chain, bybit: Chain) -> bool:
    """코드나 정식 이름 중 하나라도 맞으면 같은 네트워크로 본다."""
    ours = {_plain(n) for n in (*ALIASES.get(bithumb.name, (bithumb.name,)), bithumb.full_name)}
    theirs = {_plain(n) for n in (bybit.name, bybit.full_name)}
    return bool((ours & theirs) - {""})


@dataclass(frozen=True)
class Chain:
    name: str
    deposit: bool
    withdraw: bool
    fee: float = 0.0  # 정액 출금 수수료 (코인 수량)
    fee_rate: float = 0.0  # 정률 출금 수수료 (0.01 = 1%)
    min_withdraw: float = 0.0
    fee_min: float = 0.0  # 정률 수수료의 하한과 상한 (코인 수량)
    fee_max: float = float("inf")
    full_name: str = ""  # 'BNB Smart Chain' 같은 정식 이름

    def arrives(self, qty: float) -> float:
        """qty를 출금했을 때 도착하는 수량. 출금할 수 없으면 0."""
        if qty < self.min_withdraw:
            return 0.0
        fee = self.fee + (qty - self.fee) * self.fee_rate
        return max(0.0, qty - min(max(fee, self.fee_min), self.fee_max))


@dataclass(frozen=True)
class Route:
    open: bool
    chains: tuple[Chain, ...] = ()  # 보내는 거래소의 네트워크. 비어 있으면 수수료를 모르는 것
    guessed: bool = False  # 받는 거래소가 지원하는 네트워크인지 확실하지 않은지
    no_common: bool = False  # 두 거래소가 함께 지원하는 네트워크가 없는지

    def pick(self, qty: float) -> Chain | None:
        """qty를 보낼 네트워크. 가장 많이 도착하는 곳을 고르되, 확실하지 않으면 가장 적은 곳."""
        usable = [c for c in self.chains if c.arrives(qty) > 0]
        if not usable:
            return None
        return (min if self.guessed else max)(usable, key=lambda c: c.arrives(qty))


NO_FEE = Route(True)


def find(direction: str, bithumb: Sequence[Chain], bybit: Sequence[Chain] | None) -> Route:
    """bybit가 None이면(API 키 없음) 빗썸 정보만으로 판단한다."""
    to_bithumb = direction == TO_BITHUMB
    if bybit is None:
        if to_bithumb:
            return Route(any(c.deposit for c in bithumb))
        usable = tuple(c for c in bithumb if c.withdraw)
        chains = usable or tuple(bithumb)
        # 바이비트가 어느 네트워크를 받는지 모르므로 여러 개면 확실하지 않다
        return Route(bool(usable), chains, guessed=len(chains) > 1)

    pairs = [(h, y) for h in bithumb for y in bybit if _same(h, y)]
    guessed = not pairs
    if guessed:
        # 대응표로 판단할 수 없는 이름끼리만 같은 네트워크일 가능성이 있다.
        pairs = [
            (h, y) for h in bithumb for y in bybit
            if h.name not in ALIASES and y.name not in _KNOWN_BYBIT
        ]
        if not pairs:
            return Route(False, no_common=True)

    usable_pairs = [
        (h, y) for h, y in pairs
        if (h.deposit and y.withdraw if to_bithumb else h.withdraw and y.deposit)
    ]
    chains = dict.fromkeys(y if to_bithumb else h for h, y in usable_pairs or pairs)
    return Route(bool(usable_pairs), tuple(chains), guessed)


def received(qty: float, route: Route) -> float | None:
    """qty를 출금했을 때 도착하는 수량. 출금할 수 없으면 None."""
    if not route.chains:
        return qty
    chain = route.pick(qty)
    return chain.arrives(qty) if chain else None

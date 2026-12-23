from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Iterable

from .calc import profit, unit_prices
from .combos import COMBOS
from .config import Config
from .directions import DIRECTIONS, TO_BITHUMB
from .exchanges import FETCH_ERRORS, Exchanges, Loan
from .feeds import Feeds
from .routes import Chain, Route, find
from .store import Store
from .tracker import Episode, Event, Observation, Tracker

MARKETS_EVERY = 600.0
WALLETS_EVERY = 60.0
HEARTBEAT = 1.0
ROUNDING = 1e-6  # 소수 오차 때문에 경계에 있는 종목을 거르지 않기 위한 여유 (%)


class Monitor:
    def __init__(
        self, cfg: Config, store: Store, exchanges: Exchanges,
        on_event: Callable[[Event], None],
        on_beat: Callable[["Monitor"], None],
        on_notice: Callable[[str], None],
    ):
        self.cfg = cfg
        self.store = store
        self.api = exchanges
        self.on_event = on_event
        self.on_beat = on_beat
        self.on_notice = on_notice
        self.feeds = Feeds(self._changed, on_notice)
        self.tracker = Tracker(
            cfg.threshold_pct, cfg.exit_pct, cfg.max_gap_seconds, cfg.suspect_gross_pct
        )
        self.symbols: list[str] = []
        self.bithumb_chains: dict[str, tuple[Chain, ...]] = {}
        self.bybit_chains: dict[str, tuple[Chain, ...]] | None = None  # API 키가 없으면 None
        self.routes: dict[tuple[str, str], Route] = {}
        self.loans: dict[str, Loan] = {}  # 바이비트에서 빌려 매도할 수 있는 종목
        # 종목별로 계산할 (방향, 네트워크, 조합과 금액). 호가마다 다시 찾지 않도록 미리 만들어 둔다.
        self._plans: dict[str, list[tuple[str, Route, list[tuple[int, float]]]]] = {}
        self._dirty: set[str] = set()
        self._wake = asyncio.Event()
        self._symbols_changed = asyncio.Event()

    async def run(self) -> None:
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._refresh_loop())
                group.create_task(self._feed_loop())
                group.create_task(self._evaluate_loop())
                group.create_task(self._heartbeat_loop())
        finally:
            self._publish(self.tracker.stop())

    # 호가가 바뀌면 바로 계산한다 -------------------------------------------------

    def _changed(self, symbol: str) -> None:
        self._dirty.add(symbol)
        self._wake.set()

    async def _evaluate_loop(self) -> None:
        while True:
            await self._wake.wait()
            self._wake.clear()
            dirty, self._dirty = self._dirty, set()
            # USDT 시세는 모든 종목의 환율이므로 바뀌면 전부 다시 계산한다.
            self.evaluate(self.symbols if "USDT" in dirty else dirty)

    def evaluate(self, symbols: Iterable[str], sample: bool = False) -> None:
        usdt = self.feeds.bithumb.get("USDT")
        if usdt is None:
            return
        ts = time.time()
        events: list[Event] = []
        for symbol in symbols:
            bithumb, bybit = self.feeds.bithumb.get(symbol), self.feeds.bybit.get(symbol)
            if bithumb is None or bybit is None:
                continue
            for direction, route, targets in self._plans.get(symbol, ()):
                prices = unit_prices(direction, bithumb, bybit.best(), usdt, self.cfg)
                for combo, krw in targets:
                    key = (symbol, direction, combo)
                    if key not in self.tracker.active and self._hopeless(prices, route, krw):
                        self.tracker.touch(key, ts)
                        continue
                    p = profit(direction, krw, bithumb, bybit.book(), usdt, self.cfg, route)
                    events += self.tracker.update(
                        Observation(symbol, direction, p, route.open, ts, sample, combo)
                    )
        self._publish(events)

    def _hopeless(self, prices: tuple[float, float] | None, route: Route, krw: float) -> bool:
        """최우선 호가에 전량 체결된다고 쳐도 임계값에 못 미치는지. 대부분의 종목이 여기서 걸러진다."""
        if prices is None:
            return True
        cost, revenue = prices
        needed = 1 + (self.cfg.threshold_pct + self.cfg.extra_cost_pct - ROUNDING) / 100
        if revenue < needed * cost:
            return True
        if not route.chains:
            return False
        qty = krw / cost
        return max(c.arrives(qty) for c in route.chains) * revenue < needed * krw

    def route(self, symbol: str, direction: str) -> Route:
        return self.routes.get((symbol, direction), Route(False))

    def targets(self, symbol: str, direction: str) -> list[tuple[int, float]]:
        """이 종목·방향에서 계산할 (조합 번호, 거래 금액)."""
        # 실제 출금 수수료를 모르면 바이비트→빗썸 조합은 수집하지 않는다
        if direction == TO_BITHUMB and self.bybit_chains is None:
            return []
        margin = symbol in self.loans
        return [
            (n, c.krw) for n, c in COMBOS.items()
            if c.direction == direction and c.margin in (None, margin)
        ]

    def chain_for(self, episode: Episode) -> Chain | None:
        """이 건에서 코인을 옮길 네트워크."""
        book = self.feeds.bithumb.get(episode.symbol)
        if book is None or not book.asks:
            return None
        qty = COMBOS[episode.combo].krw / book.asks[0][0]
        return self.route(episode.symbol, episode.direction).pick(qty)

    def update_routes(self) -> None:
        """네트워크, 종목, 마진 정보가 바뀔 때마다 불러야 한다."""
        self.routes = {
            (symbol, direction): find(
                direction, chains,
                None if self.bybit_chains is None else self.bybit_chains.get(symbol, ()),
            )
            for symbol, chains in self.bithumb_chains.items()
            for direction in DIRECTIONS
        }
        self._plans = {
            symbol: [
                (direction, self.route(symbol, direction), targets)
                for direction in DIRECTIONS if (targets := self.targets(symbol, direction))
            ]
            for symbol in {*self.symbols, *self.bithumb_chains}
        }

    def _notice_unmatched(self) -> None:
        """네트워크 이름을 잘못 짝지어 조용히 빠지는 종목이 없도록 알려 준다."""
        unmatched = [s for s in self.symbols if self.route(s, TO_BITHUMB).no_common]
        if unmatched:
            self.on_notice(
                f"함께 지원하는 네트워크를 찾지 못해 알람에서 빠지는 종목 {len(unmatched)}개 "
                f"(자세히: fees 명령): {', '.join(unmatched)}"
            )

    def _publish(self, events: list[Event]) -> None:
        for event in events:  # 기록보다 알람을 먼저 낸다
            self.on_event(event)
        if events:
            self.store.save([e.episode for e in events])

    # 주기적으로 하는 일 ----------------------------------------------------------

    async def _heartbeat_loop(self) -> None:
        """호가가 그대로인 종목도 연결이 살아 있으면 계속 유지 중인 것으로 기록한다."""
        while True:
            await asyncio.sleep(HEARTBEAT)
            self.beat()

    def beat(self) -> None:
        self.evaluate(self.symbols, sample=True)
        self._publish(self.tracker.expire(time.time()))
        self.store.save(list(self.tracker.active.values()))
        self.on_beat(self)

    async def _feed_loop(self) -> None:
        while True:
            await self._symbols_changed.wait()
            self._symbols_changed.clear()
            feed = asyncio.create_task(self.feeds.run(self.symbols))
            changed = asyncio.create_task(self._symbols_changed.wait())
            try:
                await asyncio.wait((feed, changed), return_when=asyncio.FIRST_COMPLETED)
                if feed.done():
                    feed.result()  # 예상하지 못한 오류는 숨기지 않고 올린다
            finally:
                feed.cancel()
                changed.cancel()
                await asyncio.gather(feed, changed, return_exceptions=True)

    async def _refresh_loop(self) -> None:
        markets_at = wallets_at = float("-inf")
        failing = False
        while True:
            now = time.monotonic()
            try:
                # 입출금 상태와 출금 수수료를 먼저 받아야 첫 계산부터 반영할 수 있다.
                if now - wallets_at >= WALLETS_EVERY:
                    self.bithumb_chains = await self.api.bithumb_chains()
                    if self.api.has_key:
                        self.bybit_chains = await self.api.bybit_chains()
                    self.update_routes()
                    wallets_at = now
                if now - markets_at >= MARKETS_EVERY:
                    symbols = await self.api.common_symbols()
                    symbols = [s for s in symbols if s not in self.cfg.exclude]
                    self.loans = await self.api.margin_loans()
                    markets_at = now
                    self.update_routes()
                    if symbols != self.symbols:
                        self.symbols = symbols
                        self.update_routes()
                        self._notice_unmatched()
                        self._symbols_changed.set()
                if failing:
                    self.on_notice("종목·입출금 상태 조회가 복구됐습니다")
                failing = False
            except FETCH_ERRORS as e:
                if not failing:
                    self.on_notice(
                        f"종목·입출금 상태 조회 실패, 재시도합니다: {type(e).__name__} {e}"
                    )
                failing = True
            await asyncio.sleep(5)

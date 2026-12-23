"""종목·방향·조합별 알람 상태 관리. 네트워크나 저장소를 모르는 순수 로직이다."""

from __future__ import annotations

from dataclasses import dataclass

from .calc import Profit
from .causes import Moves, Prices, moves

# 에피소드 구분
ALERT = "알람"
BLOCKED = "입출금 중단"
SUSPECT = "다른 코인 의심"

# 종료 사유
BELOW = "임계값 하회"
THIN = "호가 부족·최소 출금 미달"
WALLET_CLOSED = "입출금 중단"
WALLET_REOPENED = "입출금 재개"
SUSPECTED = "다른 코인 의심"
SUSPECT_CLEARED = "의심 해제"
DATA_GAP = "데이터 끊김"
STOPPED = "관찰 중단"

# 끝을 직접 보지 못해 실제 유지 시간이 기록보다 길 수 있는 사유
UNFINISHED = (DATA_GAP, STOPPED)


# (종목, 방향, 조합 번호). 같은 종목도 조합마다 따로 추적한다.
Key = tuple[str, str, int | None]


@dataclass(frozen=True)
class Observation:
    symbol: str
    direction: str
    profit: Profit | None  # None: 호가는 받았지만 거래 금액을 채울 수 없음
    wallet_open: bool
    ts: float
    # 평균에 넣을지 여부. 호가가 바쁠 때 평균이 쏠리지 않도록 일정한 간격의 관찰만 넣는다.
    sample: bool = True
    combo: int | None = None  # 조합 번호


@dataclass
class Episode:
    symbol: str
    direction: str
    kind: str
    threshold_pct: float
    started_at: float
    last_seen: float
    partial_start: bool  # 관찰을 시작했을 때 이미 임계값을 넘고 있었는지
    start_net: float
    last_net: float
    peak_net: float
    sum_net: float
    samples: int = 1
    ended_at: float | None = None
    end_reason: str | None = None
    combo: int | None = None
    # 순수익이 가장 높았던 순간부터 임계값 아래로 내려갈 때까지의 변동 (%). 다른 사유로 끝나면 None
    bithumb_move: float | None = None
    bybit_move: float | None = None
    usdt_move: float | None = None
    arrived_move: float | None = None
    id: int | None = None

    @property
    def duration(self) -> float:
        return (self.ended_at if self.ended_at is not None else self.last_seen) - self.started_at

    @property
    def avg_net(self) -> float:
        return self.sum_net / self.samples

    @property
    def moves(self) -> Moves | None:
        if self.bithumb_move is None:
            return None
        return Moves(self.bithumb_move, self.bybit_move, self.usdt_move, self.arrived_move)

    @property
    def partial(self) -> bool:
        return bool(
            self.partial_start or self.ended_at is None or self.end_reason in UNFINISHED
        )


@dataclass(frozen=True)
class Event:
    type: str  # "start" | "end"
    episode: Episode


class Tracker:
    def __init__(self, threshold_pct: float, exit_pct: float, max_gap: float, suspect_gross_pct: float):
        self.threshold = threshold_pct
        self.exit = exit_pct
        self.max_gap = max_gap
        self.suspect_gross = suspect_gross_pct
        self.active: dict[Key, Episode] = {}
        self._seen: dict[Key, float] = {}
        self._peaks: dict[Key, Prices | None] = {}  # 진행 중인 건이 최고 순수익이었을 때의 가격

    def touch(self, key: Key, ts: float) -> None:
        """임계값을 넘지 않은 것이 확실한 관찰. 진행 중이 아닌 것에만 쓴다."""
        self._seen[key] = ts

    def update(self, obs: Observation) -> list[Event]:
        key = (obs.symbol, obs.direction, obs.combo)
        # PC 절전처럼 오래 비었다가 돌아온 경우, 빈 시간을 유지 시간에 넣지 않는다.
        events = self._expire(key, obs.ts)
        previous = self._seen.get(key)
        self._seen[key] = obs.ts
        partial_start = previous is None or obs.ts - previous > self.max_gap

        episode = self.active.get(key)
        net = obs.profit.net_pct if obs.profit else None

        if episode:
            if net is None:
                return events + [self._end(key, obs.ts, THIN)]
            if net < self.exit:
                return events + [self._end(key, obs.ts, BELOW, obs.profit.prices)]
            kind = self._kind(obs)
            if kind == episode.kind:
                episode.last_seen = obs.ts
                episode.last_net = net
                if net > episode.peak_net:
                    episode.peak_net = net
                    self._peaks[key] = obs.profit.prices
                if obs.sample:
                    episode.sum_net += net
                    episode.samples += 1
                return events
            events.append(self._end(key, obs.ts, self._switch_reason(episode.kind, kind)))

        if net is not None and net >= self.threshold:
            episode = Episode(
                obs.symbol, obs.direction, self._kind(obs), self.threshold,
                started_at=obs.ts, last_seen=obs.ts, partial_start=partial_start,
                start_net=net, last_net=net, peak_net=net, sum_net=net, combo=obs.combo,
            )
            self.active[key] = episode
            self._peaks[key] = obs.profit.prices
            events.append(Event("start", episode))
        return events

    def expire(self, now: float) -> list[Event]:
        """오래 관찰되지 않은 에피소드를 마지막 확인 시각으로 닫는다."""
        return [e for key in list(self.active) for e in self._expire(key, now)]

    def stop(self) -> list[Event]:
        return [self._end(key, ep.last_seen, STOPPED) for key, ep in list(self.active.items())]

    def _expire(self, key: Key, now: float) -> list[Event]:
        episode = self.active.get(key)
        if episode and now - episode.last_seen > self.max_gap:
            return [self._end(key, episode.last_seen, DATA_GAP)]
        return []

    def _end(self, key: Key, ts: float, reason: str, prices: Prices | None = None) -> Event:
        episode = self.active.pop(key)
        peak = self._peaks.pop(key)
        if peak and prices:
            m = moves(peak, prices)
            episode.bithumb_move, episode.bybit_move, episode.usdt_move, episode.arrived_move = m
        episode.ended_at = ts
        episode.end_reason = reason
        return Event("end", episode)

    def _kind(self, obs: Observation) -> str:
        if not obs.wallet_open:
            return BLOCKED
        if obs.profit and obs.profit.gross_pct > self.suspect_gross:
            return SUSPECT
        return ALERT

    @staticmethod
    def _switch_reason(old: str, new: str) -> str:
        if new == BLOCKED:
            return WALLET_CLOSED
        if old == BLOCKED:
            return WALLET_REOPENED
        return SUSPECTED if new == SUSPECT else SUSPECT_CLEARED

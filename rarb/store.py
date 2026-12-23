from __future__ import annotations

import sqlite3
from dataclasses import astuple, dataclass
from pathlib import Path
from statistics import median

from .causes import GROUPS, Moves, group
from .tracker import STOPPED, UNFINISHED, Episode

_COLUMNS = (
    "symbol, direction, kind, threshold_pct, started_at, last_seen, partial_start, "
    "start_net, last_net, peak_net, sum_net, samples, ended_at, end_reason, combo, "
    "bithumb_move, bybit_move, usdt_move, arrived_move"
)
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    kind TEXT NOT NULL,
    threshold_pct REAL NOT NULL,
    started_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    partial_start INTEGER NOT NULL,
    start_net REAL NOT NULL,
    last_net REAL NOT NULL,
    peak_net REAL NOT NULL,
    sum_net REAL NOT NULL,
    samples INTEGER NOT NULL,
    ended_at REAL,
    end_reason TEXT,
    combo INTEGER,
    bithumb_move REAL,
    bybit_move REAL,
    usdt_move REAL,
    arrived_move REAL
)
"""


# 처음 만든 뒤에 생긴 열. 예전 DB를 열면 추가한다
_ADDED = {
    "combo": "INTEGER", "bithumb_move": "REAL", "bybit_move": "REAL", "usdt_move": "REAL",
    "arrived_move": "REAL",
}


HOLDS = (1, 5, 10)  # 이만큼(분) 이상 유지된 횟수를 센다


class AlreadyRunning(Exception):
    pass


@dataclass(frozen=True)
class Stat:
    combo: int
    symbol: str | None  # 조합 전체를 합친 것이면 None
    kind: str | None
    symbols: int  # 종목 수
    count: int
    partial: int  # 시작이나 끝을 보지 못한 횟수
    avg_seconds: float | None  # 시작과 끝을 모두 본 건만의 평균
    median_seconds: float | None  # 위와 같은 건의 중간값
    max_seconds: float
    total_seconds: float
    peak_net: float
    sum_net: float
    samples: int
    median_net: float  # 건별 평균 순수익의 중간값
    causes: tuple[int, ...]  # 임계값 아래로 내려간 원인(GROUPS)별 횟수
    holds: tuple[int, ...]  # HOLDS의 각 시간 이상 유지된 횟수

    @property
    def avg_net(self) -> float:
        return self.sum_net / self.samples


class _Median:
    def __init__(self) -> None:
        self.values: list[float] = []

    def step(self, value: float | None) -> None:
        if value is not None:
            self.values.append(value)

    def finalize(self) -> float | None:
        return median(self.values) if self.values else None


def _cause(direction: str, *m: float | None) -> str | None:
    return None if m[0] is None else group(direction, Moves(*m))


class Store:
    def __init__(self, path: Path):
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(_SCHEMA)
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(episodes)")}
        for name, kind in _ADDED.items():
            if name not in columns:
                self._db.execute(f"ALTER TABLE episodes ADD COLUMN {name} {kind}")
        self._db.create_aggregate("median", 1, _Median)
        self._db.create_function("cause", 5, _cause, deterministic=True)
        self._db.commit()
        self._path = path
        self._lock: sqlite3.Connection | None = None

    def close(self) -> None:
        self._db.close()
        if self._lock:
            self._lock.close()

    def begin_watch(self) -> int:
        """감시를 하나만 돌리도록 잠그고, 지난 실행에서 닫히지 못한 건을 정리한다."""
        lock = sqlite3.connect(f"{self._path}.lock", timeout=0, isolation_level=None)
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as e:
            lock.close()
            raise AlreadyRunning(self._path) from e
        self._lock = lock
        with self._db:
            return self._db.execute(
                "UPDATE episodes SET ended_at = last_seen, end_reason = ? WHERE ended_at IS NULL",
                (STOPPED,),
            ).rowcount

    def save(self, episodes: list[Episode]) -> None:
        with self._db:
            for ep in episodes:
                values = astuple(ep)[:-1]
                if ep.id is None:
                    marks = ", ".join("?" * len(values))
                    ep.id = self._db.execute(
                        f"INSERT INTO episodes ({_COLUMNS}) VALUES ({marks})", values
                    ).lastrowid
                else:
                    sets = ", ".join(f"{c} = ?" for c in _COLUMNS.split(", "))
                    self._db.execute(f"UPDATE episodes SET {sets} WHERE id = ?", (*values, ep.id))

    def stats(
        self, threshold_pct: float, since: float, kinds: tuple[str, ...], combo: int
    ) -> list[Stat]:
        """한 조합의 종목별 통계. 총 유지 시간이 긴 것부터."""
        return self._stats(
            "symbol, kind", "symbol, kind", "combo = ?", threshold_pct, since, kinds, combo
        )

    def totals(
        self, threshold_pct: float, since: float, kinds: tuple[str, ...], symbol: str | None = None
    ) -> dict[int, Stat]:
        """조합별 통계. symbol을 주면 그 종목만."""
        rows = self._stats(
            "NULL, NULL", "combo", "combo IS NOT NULL AND symbol = COALESCE(?, symbol)",
            threshold_pct, since, kinds, symbol,
        )
        return {row.combo: row for row in rows}

    def _stats(
        self, names: str, by: str, where: str, threshold_pct: float, since: float,
        kinds: tuple[str, ...], value: object,
    ) -> list[Stat]:
        causes = ", ".join(f"COALESCE(SUM(cause = '{g}'), 0)" for g in GROUPS)
        holds = ", ".join(f"SUM(seconds >= {minutes * 60})" for minutes in HOLDS)
        rows = self._db.execute(
            f"""
            WITH e AS MATERIALIZED (
                SELECT combo, symbol, kind, peak_net, sum_net, samples,
                       COALESCE(ended_at, last_seen) - started_at AS seconds,
                       partial_start OR ended_at IS NULL
                           OR end_reason IN ({_marks(UNFINISHED)}) AS partial,
                       cause(direction, bithumb_move, bybit_move, usdt_move, arrived_move) AS cause
                FROM episodes
                WHERE ABS(threshold_pct - ?) < 1e-9 AND last_seen >= ?
                      AND kind IN ({_marks(kinds)}) AND {where}
            )
            SELECT combo, {names}, COUNT(DISTINCT symbol), COUNT(*), SUM(partial),
                   AVG(CASE WHEN NOT partial THEN seconds END),
                   median(CASE WHEN NOT partial THEN seconds END),
                   MAX(seconds), SUM(seconds) AS total, MAX(peak_net), SUM(sum_net), SUM(samples),
                   median(sum_net / samples), {causes}, {holds}
            FROM e GROUP BY {by} ORDER BY total DESC, symbol
            """,
            (*UNFINISHED, threshold_pct, since, *kinds, value),
        )
        a, b = -len(GROUPS) - len(HOLDS), -len(HOLDS)
        return [Stat(*row[:a], causes=row[a:b], holds=row[b:]) for row in rows]

    def episodes(self, symbol: str, threshold_pct: float, since: float) -> list[Episode]:
        """한 종목의 기록. 최근 것부터."""
        rows = self._db.execute(
            f"""
            SELECT {_COLUMNS}, id FROM episodes
            WHERE symbol = ? AND ABS(threshold_pct - ?) < 1e-9 AND last_seen >= ?
                  AND combo IS NOT NULL
            ORDER BY started_at DESC, combo
            """,
            (symbol, threshold_pct, since),
        )
        return [Episode(*row) for row in rows]

    def thresholds(self) -> list[tuple[float, int]]:
        return self._db.execute(
            "SELECT threshold_pct, COUNT(*) FROM episodes "
            "WHERE combo IS NOT NULL GROUP BY threshold_pct ORDER BY 1"
        ).fetchall()


def _marks(values: tuple) -> str:
    return ", ".join("?" * len(values))

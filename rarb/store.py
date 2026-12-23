from __future__ import annotations

import sqlite3
from dataclasses import astuple, dataclass
from pathlib import Path

from .tracker import STOPPED, UNFINISHED, Episode

_COLUMNS = (
    "symbol, direction, kind, threshold_pct, started_at, last_seen, partial_start, "
    "start_net, last_net, peak_net, sum_net, samples, ended_at, end_reason, combo"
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
    combo INTEGER
)
"""


HOLDS = (1, 5, 10)  # 이만큼(분) 이상 유지된 횟수를 센다


class AlreadyRunning(Exception):
    pass


@dataclass(frozen=True)
class Stat:
    symbol: str
    direction: str
    kind: str
    count: int
    partial: int  # 시작이나 끝을 보지 못한 횟수
    avg_seconds: float | None  # 시작과 끝을 모두 본 건만의 평균
    max_seconds: float
    total_seconds: float
    peak_net: float
    sum_net: float
    samples: int
    holds: tuple[int, ...]  # HOLDS의 각 시간 이상 유지된 횟수

    @property
    def avg_net(self) -> float:
        return self.sum_net / self.samples


class Store:
    def __init__(self, path: Path):
        self._db = sqlite3.connect(path)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(_SCHEMA)
        # 조합 기능이 생기기 전에 만든 DB
        if "combo" not in {row[1] for row in self._db.execute("PRAGMA table_info(episodes)")}:
            self._db.execute("ALTER TABLE episodes ADD COLUMN combo INTEGER")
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
        duration = "(COALESCE(ended_at, last_seen) - started_at)"
        partial = f"(partial_start OR ended_at IS NULL OR end_reason IN ({_marks(UNFINISHED)}))"
        holds = ", ".join(f"SUM({duration} >= {minutes * 60})" for minutes in HOLDS)
        rows = self._db.execute(
            f"""
            SELECT symbol, direction, kind, COUNT(*), SUM({partial}),
                   AVG(CASE WHEN NOT {partial} THEN {duration} END),
                   MAX({duration}), SUM({duration}) AS total, MAX(peak_net),
                   SUM(sum_net), SUM(samples), {holds}
            FROM episodes
            WHERE ABS(threshold_pct - ?) < 1e-9 AND last_seen >= ? AND kind IN ({_marks(kinds)})
                  AND combo = ?
            GROUP BY symbol, direction, kind
            ORDER BY total DESC, symbol
            """,
            (*UNFINISHED, *UNFINISHED, threshold_pct, since, *kinds, combo),
        )
        return [Stat(*row[:-len(HOLDS)], holds=row[-len(HOLDS):]) for row in rows]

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

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Config:
    threshold_pct: float = 0.5
    exit_margin_pct: float = 0.0
    bithumb_fee_pct: float = 0.04
    bybit_fee_pct: float = 0.1
    extra_cost_pct: float = 0.0
    max_gap_seconds: float = 60.0
    suspect_gross_pct: float = 30.0
    exclude: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.exit_margin_pct < 0:
            raise ValueError("exit_margin_pct는 0 이상이어야 합니다")
        if self.max_gap_seconds < 5:
            raise ValueError("max_gap_seconds는 5 이상이어야 합니다")

    @property
    def exit_pct(self) -> float:
        return self.threshold_pct - self.exit_margin_pct


def bybit_key(path: Path = ROOT / ".env") -> tuple[str, str] | None:
    """바이비트 API 키와 시크릿. 환경 변수가 .env보다 우선한다."""
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, sep, value = line.partition("=")
            if sep and not name.lstrip().startswith("#"):
                values[name.strip()] = value.strip().strip("\"'")
    values.update(os.environ)
    key, secret = values.get("BYBIT_API_KEY", ""), values.get("BYBIT_API_SECRET", "")
    if bool(key) != bool(secret):
        raise ValueError("BYBIT_API_KEY와 BYBIT_API_SECRET을 모두 넣어야 합니다")
    return (key, secret) if key else None


def load(path: Path) -> Config:
    with open(path, "rb") as f:
        data = tomllib.load(f)
    unknown = set(data) - {f.name for f in fields(Config)}
    if unknown:
        raise ValueError(f"알 수 없는 설정: {', '.join(sorted(unknown))}")
    if "exclude" in data:
        data["exclude"] = tuple(s.upper() for s in data["exclude"])
    return Config(**data)

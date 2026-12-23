from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
import time
import tomllib
import unicodedata
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .causes import GROUPS, describe
from .combos import AMOUNTS, COMBOS, fmt_krw
from .config import ROOT, Config, bybit_key, load
from .directions import DIRECTIONS, TO_BITHUMB
from .exchanges import FETCH_ERRORS, AuthError, Exchanges, Loan
from .feeds import FEED_ERRORS, Feeds
from .monitor import Monitor
from .routes import Chain, Route, find, received
from .store import HOLDS, AlreadyRunning, Stat, Store
from .tracker import ALERT, BLOCKED, SUSPECT, Episode, Event

KST = timezone(timedelta(hours=9))  # 서버 시간대와 상관없이 한국 시간으로 표시
SUMMARY_EVERY = 60.0
STAT_ROWS = 10  # 조합별 통계에서 보여줄 종목 수
RECENT_ROWS = 20  # 종목 통계에서 보여줄 최근 기록 수
HOLD_HEADERS = tuple(f"{minutes}분+" for minutes in HOLDS)
RED, GREEN, DIM, RESET = "\033[91m", "\033[92m", "\033[2m", "\033[0m"
STAT_NOTE = (
    "미완결: 시작이나 끝을 보지 못한 건. 평균·중간 유지에서는 빠지고, 나머지에는 본 만큼만 들어갑니다.\n"
    "중간: 순서대로 세웠을 때 가운데 값. 중간 순수익은 건별 평균 순수익의 가운데 값입니다.\n"
    f"{'·'.join(HOLD_HEADERS)}: 그 시간 이상 유지된 횟수\n"
    "종료 원인: 순수익이 가장 높았던 순간보다 어느 거래소의 가격이 불리하게 움직여 끝났는지.\n"
    "  그 외는 USDT 가격이나 출금 수수료 때문인 건. 임계값 하회로 끝난 건만 세고, 원인을 남기기 전의 기록은 빠집니다."
)


# 출력 도우미 ---------------------------------------------------------------------

def fmt_duration(seconds: float) -> str:
    if seconds < 10:
        return f"{seconds:.1f}초"
    s = round(seconds)
    if s < 60:
        return f"{s}초"
    if s < 3600:
        return f"{s // 60}분 {s % 60}초"
    return f"{s // 3600}시간 {s % 3600 // 60}분"


def fmt_fee(chain: Chain) -> str:
    parts = [f"{chain.fee_rate * 100:g}%"] if chain.fee_rate else []
    if chain.fee:
        parts.insert(0, f"{chain.fee:,.8f}".rstrip("0").rstrip(".") + "개")
    return "+".join(parts) or "무료"


def fmt_cause(ep: Episode) -> str:
    """예: ': 빗썸 상승 / 최고점보다 빗썸 +0.62%, 바이비트 -0.05%'"""
    m = ep.moves
    if m is None:
        return ""
    cause = describe(ep.direction, m)
    text = f": {cause} / 최고점보다 빗썸 {m.bithumb:+.2f}%, 바이비트 {m.bybit:+.2f}%"
    return text + (f", USDT {m.usdt:+.2f}%" if "USDT" in cause else "")


def pad(text: str, width: int, right: bool = False) -> str:
    """한글은 두 칸을 차지하므로 화면 폭 기준으로 맞춘다."""
    shown = sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)
    space = " " * max(0, width - shown)
    return space + text if right else text + space


def print_table(rows: Sequence[Sequence[str]], widths: Sequence[int], right: Sequence[int]) -> None:
    for row in rows:
        print(" ".join(pad(c, w, i in right) for i, (c, w) in enumerate(zip(row, widths))).rstrip())


# 감시 ----------------------------------------------------------------------------

class Console:
    def __init__(self) -> None:
        self.color = sys.stdout.isatty()
        self._summary_at: float | None = None

    def line(self, text: str, color: str = "") -> None:
        text = f"{datetime.now(KST):%m-%d %H:%M:%S} {text}"
        print(f"{color}{text}{RESET}" if color and self.color else text, flush=True)

    def notice(self, text: str) -> None:
        self.line(f"[안내] {text}", DIM)

    def event(self, event: Event, chain: Chain | None, guessed: bool, loan: Loan | None) -> None:
        ep = event.episode
        if ep.kind != ALERT:
            return
        head = f"조합{ep.combo} {pad(ep.symbol, 8)} {ep.direction}"
        if event.type == "start":
            note = f"  출금 {chain.name} {fmt_fee(chain)}" if chain else ""
            note += " (네트워크 확인 필요)" if guessed else ""
            note += f"  대여 이자 {loan.hourly_pct:.4f}%/시간" if loan else ""
            note += "  (관찰 시작 전부터)" if ep.partial_start else ""
            bell = "\a" if self.color else ""
            self.line(f"[발생] {head}  순수익 {ep.start_net:+.2f}%{note}{bell}", GREEN)
        else:
            more = " 이상" if ep.partial else ""
            self.line(
                f"[종료] {head}  유지 {fmt_duration(ep.duration)}{more}  "
                f"최고 {ep.peak_net:+.2f}%  ({ep.end_reason}{fmt_cause(ep)})", RED,
            )

    def beat(self, monitor: Monitor) -> None:
        now = time.monotonic()
        if not monitor.feeds.bybit or not monitor.feeds.bithumb or (
            self._summary_at is not None and now - self._summary_at < SUMMARY_EVERY
        ):
            return
        self._summary_at = now
        episodes = sorted(monitor.tracker.active.values(), key=lambda e: -e.last_net)
        alerts = [e for e in episodes if e.kind == ALERT]
        counts = ", ".join(f"조합{n} {sum(e.combo == n for e in alerts)}건" for n in COMBOS)
        text = f"[현황] {len(monitor.symbols)}종목 감시, 진행 중 {len(alerts)}건 ({counts})"
        if alerts:
            text += ": " + ", ".join(
                f"조합{e.combo} {e.symbol} {e.last_net:+.2f}% ({fmt_duration(e.duration)})"
                for e in alerts[:5]
            )
            if len(alerts) > 5:
                text += f" 외 {len(alerts) - 5}건"
        for kind in (BLOCKED, SUSPECT):
            if n := sum(e.kind == kind for e in episodes):
                text += f" / {kind} {n}건"
        self.line(text, DIM)


async def _watch(cfg: Config, store: Store, console: Console, key: tuple[str, str] | None) -> None:
    exchanges = Exchanges(key)

    def on_event(event: Event) -> None:
        ep = event.episode
        console.event(
            event, monitor.chain_for(ep), monitor.route(ep.symbol, ep.direction).guessed,
            monitor.loans.get(ep.symbol),
        )

    try:
        if key:
            try:
                await exchanges.bybit_chains()
            except AuthError:
                raise  # 키가 잘못됐으면 시작하지 않는다
            except FETCH_ERRORS:
                pass  # 일시적인 오류는 감시 루프가 다시 시도한다
        monitor = Monitor(cfg, store, exchanges, on_event, console.beat, console.notice)
        await monitor.run()
    finally:
        await exchanges.close()


def watch(cfg: Config, store: Store, key: tuple[str, str] | None) -> int:
    console = Console()
    try:
        leftover = store.begin_watch()
    except AlreadyRunning as e:
        print(f"이미 감시가 실행 중입니다: {e}", file=sys.stderr)
        return 1
    if leftover:
        console.notice(f"지난 실행에서 끝나지 않은 {leftover}건을 '관찰 중단'으로 닫았습니다")
    extra = f", 추가 비용 {cfg.extra_cost_pct:g}%" if cfg.extra_cost_pct else ""
    console.notice(
        f"임계값 {cfg.threshold_pct:g}% / 매매 수수료 빗썸 {cfg.bithumb_fee_pct:g}%, "
        f"바이비트 {cfg.bybit_fee_pct:g}% / 출금은 종목별 실제 수수료{extra}  (종료: Ctrl+C)"
    )
    for n, combo in COMBOS.items():
        skip = combo.direction == TO_BITHUMB and not key
        note = "  → API 키가 없어 수집하지 않습니다 (README 참고)" if skip else ""
        console.notice(f"조합{n}: {combo.name}{note}")
    try:
        asyncio.run(_watch(cfg, store, console, key))
    except AuthError as e:
        print(f"{e}\n.env의 API 키를 확인하세요.", file=sys.stderr)
        return 2  # 다시 시작해도 풀리지 않는 설정 오류 (deploy/rarb.service)
    except KeyboardInterrupt:
        console.notice("감시를 마쳤습니다")
    return 0


# 통계 ----------------------------------------------------------------------------

STAT_HEADERS = ("횟수", "미완결", "평균 유지", "중간 유지", "최장 유지", "총 유지",
                "평균 순수익", "중간 순수익", "최고", *HOLD_HEADERS)
STAT_WIDTHS = (6, 6, 11, 11, 11, 11, 11, 11, 8, 5, 5, 5)


def stats(cfg: Config, store: Store, days: float, show_all: bool) -> int:
    kinds = (ALERT, BLOCKED, SUSPECT) if show_all else (ALERT,)
    since = time.time() - days * 86400
    totals = store.totals(cfg.threshold_pct, since, (ALERT,))
    print(f"최근 {days:g}일, 임계값 {cfg.threshold_pct:g}%\n")
    print_table(
        [("조합", "종목", *STAT_HEADERS)] + [
            (f"조합{n}", str(totals[n].symbols), *_stat_cells(totals[n])) if n in totals
            else (f"조합{n}", "0", "0") for n in COMBOS
        ],
        widths=(6, 5, *STAT_WIDTHS), right=range(1, 14),
    )
    _print_causes(totals, COMBOS)
    for n, combo in COMBOS.items():
        if rows := store.stats(cfg.threshold_pct, since, kinds, n):
            print(f"\n■ 조합{n}: {combo.name}")
            print_table(
                [("종목", *STAT_HEADERS, "주 종료 원인", "구분" if show_all else "")] + [
                    (r.symbol, *_stat_cells(r), _main_cause(r), r.kind if show_all else "")
                    for r in rows[:STAT_ROWS]
                ],
                widths=(8, *STAT_WIDTHS, 13, 0), right=range(1, 14),
            )
            if len(rows) > STAT_ROWS:
                print(f"  … 총 유지 시간이 긴 {STAT_ROWS}개만 표시 (전체 {len(rows)}개)")
    print(f"\n{STAT_NOTE}")
    print("종목 하나를 자세히 보려면: stats 종목이름 (예: stats CC)")
    _print_other_thresholds(cfg, store)
    return 0


def symbol_stats(cfg: Config, store: Store, symbol: str, days: float, show_all: bool) -> int:
    kinds = (ALERT, BLOCKED, SUSPECT) if show_all else (ALERT,)
    since = time.time() - days * 86400
    found = store.episodes(symbol, cfg.threshold_pct, since)
    episodes = [e for e in found if e.kind in kinds]
    print(f"{symbol}, 최근 {days:g}일, 임계값 {cfg.threshold_pct:g}%\n")
    if episodes:
        totals = store.totals(cfg.threshold_pct, since, kinds, symbol)
        print_table(
            [("조합", *STAT_HEADERS)]
            + [(f"조합{n}", *_stat_cells(totals[n])) for n in COMBOS if n in totals],
            widths=(6, *STAT_WIDTHS), right=range(1, 13),
        )
        _print_causes(totals, [n for n in COMBOS if n in totals])
        print("\n■ 최근 기록 (빗썸·바이비트: 순수익이 가장 높았던 순간부터 끝날 때까지의 가격 변동)")
        print_table(
            [("시작", "조합", "유지", "평균 순수익", "최고", "빗썸", "바이비트", "종료 사유",
              "구분" if show_all else "")]
            + [_episode_row(e, show_all) for e in episodes[:RECENT_ROWS]],
            widths=(15, 7, 18, 12, 9, 8, 9, 26, 0), right=range(2, 7),
        )
        if len(episodes) > RECENT_ROWS:
            print(f"  … 최근 {RECENT_ROWS}건만 표시 (전체 {len(episodes)}건)")
        print(f"\n{STAT_NOTE}")
    else:
        print("알람 기록이 없습니다.")
    if hidden := len(found) - len(episodes):
        print(f"입출금 중단·의심으로 알람을 내지 않은 기록이 {hidden}건 있습니다. --all로 볼 수 있습니다.")
    _print_other_thresholds(cfg, store)
    return 0


def _stat_cells(s: Stat) -> tuple[str, ...]:
    return (
        str(s.count), str(s.partial),
        *("-" if t is None else fmt_duration(t) for t in (s.avg_seconds, s.median_seconds)),
        fmt_duration(s.max_seconds), fmt_duration(s.total_seconds),
        f"{s.avg_net:+.2f}%", f"{s.median_net:+.2f}%", f"{s.peak_net:+.2f}%", *map(str, s.holds),
    )


def _print_causes(totals: dict[int, Stat], combos: Iterable[int]) -> None:
    print("\n■ 종료 원인")
    rows = []
    for n in combos:
        combo = COMBOS[n]
        counts = totals[n].causes if n in totals else (0,) * len(GROUPS)
        known = sum(counts)
        rows.append((
            f"조합{n}", combo.direction, fmt_krw(combo.krw), combo.target,
            *(f"{c} ({c / known:.0%})" if known else "-" for c in counts),
        ))
    print_table(
        [("조합", "방향", "금액", "대상", *GROUPS)] + rows,
        widths=(6, 14, 8, 14, *(12,) * len(GROUPS)), right=(2, *range(4, 4 + len(GROUPS))),
    )


def _main_cause(s: Stat) -> str:
    top = max(s.causes)
    return f"{GROUPS[s.causes.index(top)]} {top / sum(s.causes):.0%}" if top else "-"


def _episode_row(e: Episode, show_all: bool) -> tuple[str, ...]:
    m = e.moves
    return (
        f"{datetime.fromtimestamp(e.started_at, KST):%m-%d %H:%M:%S}", f"조합{e.combo}",
        fmt_duration(e.duration) + (" 이상" if e.partial else ""),
        f"{e.avg_net:+.2f}%", f"{e.peak_net:+.2f}%",
        *([f"{x:+.2f}%" for x in (m.bithumb, m.bybit)] if m else ["-", "-"]),
        describe(e.direction, m) if m else e.end_reason or "진행 중",
        e.kind if show_all else "",
    )


def _print_other_thresholds(cfg: Config, store: Store) -> None:
    others = [f"{t:g}% ({n}건)" for t, n in store.thresholds() if abs(t - cfg.threshold_pct) > 1e-9]
    if others:
        print(f"다른 임계값의 기록: {', '.join(others)}. --threshold로 볼 수 있습니다.")


# 목록 ----------------------------------------------------------------------------

async def _fetch_fees(key: tuple[str, str] | None):
    exchanges = Exchanges(key)

    async def bybit_chains():
        return await exchanges.bybit_chains() if key else None

    try:
        symbols, bithumb, bybit = await asyncio.gather(
            exchanges.common_symbols(), exchanges.bithumb_chains(), bybit_chains()
        )
        prices = await Feeds(lambda _: None, lambda _: None).best_bids(symbols)
        return symbols, bithumb, bybit, prices
    finally:
        await exchanges.close()


def fees(cfg: Config, key: tuple[str, str] | None) -> int:
    try:
        symbols, bithumb, bybit, prices = asyncio.run(_fetch_fees(key))
    except (*FETCH_ERRORS, *FEED_ERRORS) as e:
        print(f"조회 실패: {e}", file=sys.stderr)
        return 1
    symbols = [s for s in symbols if s not in cfg.exclude and s in prices]
    for direction in DIRECTIONS:
        print(f"\n■ {direction} 출금 수수료")
        if direction == TO_BITHUMB and bybit is None:
            print("바이비트 API 키가 있어야 볼 수 있습니다. README의 'API 키' 항목을 보세요.")
            continue
        routes = {
            s: find(direction, bithumb.get(s, ()), None if bybit is None else bybit.get(s, ()))
            for s in symbols
        }
        _print_fees(routes, prices)
    if bybit is not None:
        unmatched = [s for s in symbols if routes[s].no_common]
        print(f"\n■ 함께 지원하는 네트워크를 찾지 못한 종목 {len(unmatched)}개")
        for s in unmatched:
            ours, theirs = (
                ", ".join(f"{c.name}({c.full_name})" for c in chains.get(s, ())) or "-"
                for chains in (bithumb, bybit)
            )
            print(f"{pad(s, 10)} 빗썸 {ours} / 바이비트 {theirs}")
    return 0


def _print_fees(routes: dict[str, Route], prices: dict[str, float]) -> None:
    rows = []
    for s, route in routes.items():
        if route.open:
            costs = []
            for krw in AMOUNTS:
                qty = krw / prices[s]
                arrived = received(qty, route)
                costs.append(float("inf") if arrived is None else (1 - arrived / qty) * 100)
            chain = route.pick(AMOUNTS[-1] / prices[s]) or route.chains[0]
            rows.append((costs, s, chain, route.guessed))
    rows.sort(key=lambda r: (r[0], r[1]))
    print_table(
        [("종목", "네트워크", "수수료", *(fmt_krw(krw) for krw in AMOUNTS), "")] + [
            (
                s, chain.name, fmt_fee(chain),
                *("출금 불가" if c == float("inf") else f"{c:.2f}%" for c in costs),
                "네트워크 확인 필요" if guessed else "",
            )
            for costs, s, chain, guessed in rows
        ],
        widths=(12, 16, 22, 11, 11, 0), right=(2, 3, 4),
    )
    closed = [s for s, r in routes.items() if not r.open and not r.no_common]
    print(f"입출금 중단 {len(closed)}개: {', '.join(closed) or '-'}")


async def _fetch_margin() -> tuple[list[str], dict[str, Loan]]:
    exchanges = Exchanges()
    try:
        return await asyncio.gather(exchanges.common_symbols(), exchanges.margin_loans())
    finally:
        await exchanges.close()


def margin(cfg: Config) -> int:
    try:
        symbols, loans = asyncio.run(_fetch_margin())
    except FETCH_ERRORS as e:
        print(f"조회 실패: {type(e).__name__} {e}", file=sys.stderr)
        return 1
    symbols = [s for s in symbols if s not in cfg.exclude]
    rows = sorted((s for s in symbols if s in loans), key=lambda s: (loans[s].hourly_pct, s))
    print_table(
        [("종목", "시간당 이자", "하루 이자", "최대 대여 수량")] + [
            (
                s, f"{loans[s].hourly_pct:.4f}%", f"{loans[s].hourly_pct * 24:.3f}%",
                f"{loans[s].max_qty:,.0f}",
            )
            for s in rows
        ],
        widths=(12, 12, 12, 18), right=(1, 2, 3),
    )
    print(f"\n공통 종목 {len(symbols)}개 중 {len(rows)}개를 빌려서 매도할 수 있습니다 (일반 등급 기준).")
    print("불가:", ", ".join(s for s in symbols if s not in loans))
    return 0


# 명령어 --------------------------------------------------------------------------

def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    config = argparse.ArgumentParser(add_help=False)
    config.add_argument("--config", type=Path, default=ROOT / "config.toml", help="설정 파일")
    records = argparse.ArgumentParser(add_help=False, parents=[config])
    records.add_argument("--threshold", type=float, help="순수익 임계값 (%%). 설정 파일보다 우선")
    records.add_argument("--db", type=Path, default=ROOT / "rarb.db", help="기록 파일")

    parser = argparse.ArgumentParser(
        prog="rarb", description="빗썸-바이비트 현물 차익 모니터. 명령어를 생략하면 watch를 실행합니다."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("watch", parents=[records], help="모든 조합을 감시하고 기록 (기본)")
    p_stats = commands.add_parser("stats", parents=[records], help="조합별 유지 시간 통계")
    p_stats.add_argument("symbol", nargs="?", type=str.upper, help="종목 (예: CC). 생략하면 전체")
    p_stats.add_argument("--days", type=float, default=7, help="최근 며칠 (기본 7)")
    p_stats.add_argument("--all", action="store_true", help="입출금 중단·의심 건도 포함")
    commands.add_parser("fees", parents=[config], help="종목별 출금 수수료 목록")
    commands.add_parser("margin", parents=[config], help="바이비트에서 빌려서 매도할 수 있는 종목 목록")

    argv = sys.argv[1:]
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help")):
        argv = ["watch", *argv]
    args = parser.parse_args(argv)

    try:
        cfg = load(args.config)
        key = bybit_key()
    except (OSError, ValueError, TypeError, tomllib.TOMLDecodeError) as e:
        print(f"설정 오류: {e}", file=sys.stderr)
        return 2
    if args.command == "margin":
        return margin(cfg)
    if args.command == "fees":
        return fees(cfg, key)

    if args.threshold is not None:
        cfg = dataclasses.replace(cfg, threshold_pct=args.threshold)
    store = Store(args.db)
    try:
        if args.command == "watch":
            return watch(cfg, store, key)
        if args.symbol:
            return symbol_stats(cfg, store, args.symbol, args.days, args.all)
        return stats(cfg, store, args.days, args.all)
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())

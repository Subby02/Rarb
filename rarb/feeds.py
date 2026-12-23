"""두 거래소의 호가를 WebSocket으로 받아 최신 상태로 유지한다."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing, suppress

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from .calc import Book

BITHUMB_WS = "wss://ws-api.bithumb.com/websocket/v1"
BYBIT_WS = "wss://stream.bybit.com/v5/public/spot"

BITHUMB_CODES = 200  # 연결 하나가 구독하는 종목 수. 빗썸 제한은 250개
BYBIT_ARGS = 10  # 구독 요청 한 번에 담는 종목 수
SILENCE = 10.0  # 평소 초당 수백 건이 오므로 이만큼 조용하면 끊긴 것으로 본다 (초)
MAX_BACKOFF = 30.0
CLOSE_TIMEOUT = 1.0  # 종료 응답을 기다리는 시간. 길면 Ctrl+C 후 늦게 꺼진다 (초)

FEED_ERRORS = (OSError, WebSocketException, ValueError, KeyError, TypeError)


class LiveBook:
    """바이비트 호가창. 처음에 전체를 받고 이후 바뀐 가격만 받아 고친다."""

    def __init__(self) -> None:
        self._bids: dict[float, float] = {}
        self._asks: dict[float, float] = {}
        self._book: Book | None = None  # 바뀌기 전까지 다시 쓴다
        self._best: tuple[float, float] | None = None

    def apply(self, message: dict) -> None:
        self._book = self._best = None
        if message["type"] == "snapshot":
            self._bids.clear()
            self._asks.clear()
        for side, rows in ((self._bids, message["data"]["b"]), (self._asks, message["data"]["a"])):
            for price, size in rows:
                if float(size) == 0:
                    side.pop(float(price), None)
                else:
                    side[float(price)] = float(size)

    def book(self) -> Book:
        if self._book is None:
            self._book = Book(
                bids=sorted(self._bids.items(), reverse=True), asks=sorted(self._asks.items())
            )
        return self._book

    def best(self) -> tuple[float, float]:
        """(최우선 매수호가, 최우선 매도호가). 비어 있으면 0과 무한대."""
        if self._best is None:
            self._best = (max(self._bids, default=0.0), min(self._asks, default=float("inf")))
        return self._best


def bithumb_book(message: dict) -> Book:
    units = message["orderbook_units"]
    return Book(
        bids=[(u["bid_price"], u["bid_size"]) for u in units if u["bid_price"] and u["bid_size"]],
        asks=[(u["ask_price"], u["ask_size"]) for u in units if u["ask_price"] and u["ask_size"]],
    )


class Feeds:
    def __init__(self, on_change: Callable[[str], None], on_notice: Callable[[str], None]):
        self.on_change = on_change
        self.on_notice = on_notice
        # 연결이 끊긴 종목은 지워서, 오래된 호가로 계산하는 일이 없게 한다.
        self.bithumb: dict[str, Book] = {}
        self.bybit: dict[str, LiveBook] = {}

    async def run(self, symbols: list[str]) -> None:
        codes = ["USDT", *symbols]
        chunks = [codes[i:i + BITHUMB_CODES] for i in range(0, len(codes), BITHUMB_CODES)]
        async with asyncio.TaskGroup() as group:
            for n, chunk in enumerate(chunks, 1):
                group.create_task(self._keep(f"빗썸 호가 {n}", self._bithumb, chunk, self.bithumb))
            group.create_task(self._keep("바이비트 호가", self._bybit, symbols, self.bybit))

    async def best_bids(self, symbols: list[str], timeout: float = 10.0) -> dict[str, float]:
        """빗썸 호가창을 한 번씩 받아 최우선 매수호가를 돌려준다. 시간 안에 못 받은 종목은 빠진다."""
        async def fill(chunk: list[str]) -> None:
            left = set(chunk)
            async with aclosing(self._bithumb(chunk)) as stream:
                async for symbol in stream:
                    left.discard(symbol)
                    if not left:
                        return

        with suppress(TimeoutError):
            async with asyncio.timeout(timeout):
                await asyncio.gather(*(
                    fill(symbols[i:i + BITHUMB_CODES])
                    for i in range(0, len(symbols), BITHUMB_CODES)
                ))
        return {s: b.bids[0][0] for s, b in self.bithumb.items() if b.bids}

    async def _keep(self, name: str, stream: Callable, symbols: list[str], books: dict) -> None:
        """연결을 유지한다. 끊기면 간격을 늘려 가며 다시 연결한다."""
        failing, delay = False, 1.0
        while True:
            try:
                async for symbol in stream(symbols):
                    if failing:
                        self.on_notice(f"{name} 연결이 복구됐습니다")
                        failing, delay = False, 1.0
                    self.on_change(symbol)
            except FEED_ERRORS as e:
                if not failing:
                    self.on_notice(f"{name} 연결 끊김, 다시 연결합니다: {type(e).__name__} {e}")
                failing = True
            finally:
                for symbol in symbols:
                    books.pop(symbol, None)
            await asyncio.sleep(delay)
            delay = min(delay * 2, MAX_BACKOFF)

    async def _bithumb(self, symbols: list[str]) -> AsyncIterator[str]:
        async with connect(BITHUMB_WS, close_timeout=CLOSE_TIMEOUT) as ws:
            await ws.send(json.dumps([
                {"ticket": "rarb"},
                {"type": "orderbook", "codes": [f"KRW-{s}" for s in symbols]},
            ]))
            while True:
                message = await _receive(ws)
                if "error" in message:
                    raise ValueError(message["error"])
                if message.get("type") != "orderbook":
                    continue
                symbol = message["code"].removeprefix("KRW-")
                self.bithumb[symbol] = bithumb_book(message)
                yield symbol

    async def _bybit(self, symbols: list[str]) -> AsyncIterator[str]:
        async with connect(BYBIT_WS, close_timeout=CLOSE_TIMEOUT) as ws:
            for i in range(0, len(symbols), BYBIT_ARGS):
                args = [f"orderbook.50.{s}USDT" for s in symbols[i:i + BYBIT_ARGS]]
                await ws.send(json.dumps({"op": "subscribe", "args": args}))
            ping = asyncio.create_task(_ping(ws))
            try:
                while True:
                    message = await _receive(ws)
                    if "topic" not in message:
                        if message.get("success") is False:
                            self.on_notice(f"바이비트 구독 실패: {message.get('ret_msg')}")
                        continue
                    symbol = message["data"]["s"].removesuffix("USDT")
                    if message["type"] == "snapshot":
                        self.bybit[symbol] = LiveBook()
                    self.bybit[symbol].apply(message)
                    yield symbol
            finally:
                ping.cancel()


async def _receive(ws: ClientConnection) -> dict:
    async with asyncio.timeout(SILENCE):
        return json.loads(await ws.recv())


async def _ping(ws: ClientConnection) -> None:
    with suppress(WebSocketException):
        while True:
            await asyncio.sleep(20)
            await ws.send('{"op": "ping"}')

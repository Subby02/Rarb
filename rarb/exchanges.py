"""빗썸과 바이비트 공개 REST API 조회. API 키가 필요 없다."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from dataclasses import dataclass

import httpx

from .routes import Chain

BITHUMB = "https://api.bithumb.com"
BYBIT = "https://api.bybit.com/v5"


class ApiError(Exception):
    pass


class AuthError(ApiError):
    """API 키 문제. 다시 시도해도 풀리지 않는다."""


# 잘못된 키, 서명 오류, 권한 없음, 인증 실패, 허용되지 않은 IP, 만료된 키
AUTH_CODES = {10003, 10004, 10005, 10007, 10010, 33004}


# 조회 실패로 취급할 예외. 응답 형식이 바뀐 경우(KeyError 등)도 포함한다.
FETCH_ERRORS = (httpx.HTTPError, ApiError, ValueError, KeyError, TypeError, IndexError)


@dataclass(frozen=True)
class Loan:
    hourly_pct: float  # 시간당 이자율 (%)
    max_qty: float  # 일반 등급(No VIP)이 빌릴 수 있는 최대 수량


class Exchanges:
    def __init__(self, bybit_key: tuple[str, str] | None = None) -> None:
        self._bybit_key = bybit_key
        self._http = httpx.AsyncClient(timeout=10, headers={"User-Agent": "rarb-monitor"})

    async def close(self) -> None:
        await self._http.aclose()

    @property
    def has_key(self) -> bool:
        return self._bybit_key is not None

    async def _get(self, url: str, headers: dict[str, str] | None = None, **params: object):
        r = await self._http.get(url, params=params, headers=headers)
        r.raise_for_status()
        return r.json()

    async def common_symbols(self) -> list[str]:
        """빗썸 원화마켓과 바이비트 USDT 현물에 모두 상장된 종목."""
        markets, instruments = await asyncio.gather(
            self._get(f"{BITHUMB}/v1/market/all"), self._bybit_spot()
        )
        bithumb = {m["market"][4:] for m in markets if m["market"].startswith("KRW-")}
        return sorted((bithumb & set(instruments)) - {"USDT"})

    async def margin_loans(self) -> dict[str, Loan]:
        """바이비트 현물 마진으로 빌려서 USDT 마켓에 팔 수 있는 종목."""
        instruments, data = await asyncio.gather(
            self._bybit_spot(),
            self._bybit("spot-margin-trade/data", vipLevel="No VIP"),
        )
        # 빌릴 수는 있어도 마진 거래가 안 되는 종목(marginTrading이 none)이 있어 둘 다 확인한다.
        return {
            c["currency"]: Loan(float(c["hourlyBorrowRate"]) * 100, float(c["maxBorrowingAmount"]))
            for c in data["vipCoinList"][0]["list"]
            if c["borrowable"]
            and instruments.get(c["currency"], {}).get("marginTrading", "none") != "none"
        }

    async def _bybit(self, path: str, **params: object) -> dict:
        data = await self._get(f"{BYBIT}/{path}", **params)
        if data["retCode"] != 0:
            raise ApiError(f"바이비트 {path}: {data['retMsg']}")
        return data["result"]

    async def _bybit_spot(self) -> dict[str, dict]:
        """거래 중인 USDT 현물 종목 정보."""
        result = await self._bybit("market/instruments-info", category="spot", limit=1000)
        return {
            i["baseCoin"]: i for i in result["list"]
            if i["quoteCoin"] == "USDT" and i["status"] == "Trading"
        }

    async def bybit_chains(self) -> dict[str, tuple[Chain, ...]]:
        """바이비트 종목별 네트워크의 입출금 상태와 출금 수수료. API 키가 필요하다."""
        assert self._bybit_key is not None
        key, secret = self._bybit_key
        # PC 시계가 틀려도 서명이 거절되지 않도록 바이비트 시각을 쓴다.
        now = await self._bybit("market/time")
        timestamp, window = str(int(now["timeNano"]) // 1_000_000), "10000"
        signature = hmac.new(
            secret.encode(), f"{timestamp}{key}{window}".encode(), hashlib.sha256
        ).hexdigest()
        data = await self._get(f"{BYBIT}/asset/coin/query-info", headers={
            "X-BAPI-API-KEY": key, "X-BAPI-TIMESTAMP": timestamp,
            "X-BAPI-RECV-WINDOW": window, "X-BAPI-SIGN": signature,
        })
        if data["retCode"] != 0:
            error = AuthError if data["retCode"] in AUTH_CODES else ApiError
            raise error(f"바이비트 출금 수수료: {data['retMsg']} ({data['retCode']})")
        return {
            row["coin"]: tuple(
                Chain(
                    name=c["chain"].upper(),
                    deposit=c["chainDeposit"] == "1",
                    # 수수료가 비어 있으면 출금을 지원하지 않는 네트워크다.
                    withdraw=c["chainWithdraw"] == "1" and c["withdrawFee"] != "",
                    fee=float(c["withdrawFee"] or 0),
                    fee_rate=float(c["withdrawPercentageFee"] or 0),
                    min_withdraw=float(c["withdrawMin"] or 0),
                    full_name=c.get("chainType") or "",
                )
                for c in row["chains"]
            )
            for row in data["result"]["rows"]
        }

    async def bithumb_chains(self) -> dict[str, tuple[Chain, ...]]:
        """빗썸 종목별 네트워크의 입출금 상태와 출금 수수료."""
        status, networks, fees = await asyncio.gather(
            self._get(f"{BITHUMB}/public/assetsstatus/multichain/ALL"),
            self._get(f"{BITHUMB}/public/network-info"),
            self._get(f"{BITHUMB}/v2/fee/inout/ALL"),
        )
        for data in (status, networks):
            if data["status"] != "0000":
                raise ApiError(f"빗썸 입출금 상태: {data}")
        # 상태는 네트워크 코드(BASE_ETH)로, 수수료는 이름(BASE)으로 와서 이어 준다.
        codes = {n["net_name"]: n["net_type"] for n in networks["data"]}
        full_names = {n["net_type"]: n["net_name"] for n in networks["data"]}
        fee_rows = {
            (coin["currency"], codes.get(n["net_name"])): n
            for coin in fees for n in coin["networks"]
        }
        result: dict[str, tuple[Chain, ...]] = {}
        for row in status["data"]:
            chain = Chain(
                row["net_type"], row["deposit_status"] == 1, row["withdrawal_status"] == 1,
                full_name=full_names.get(row["net_type"], ""),
                **_bithumb_fee(fee_rows.get((row["currency"], row["net_type"]))),
            )
            result[row["currency"]] = (*result.get(row["currency"], ()), chain)
        return result


def _bithumb_fee(row: dict | None) -> dict[str, float]:
    if row is None or (row["withdraw_rate"] is None and row["withdraw_fee_quantity"] is None):
        # 수수료를 알 수 없으면 0원으로 보지 않고 빗썸에서 가장 흔한 1%로 계산한다.
        return {"fee_rate": 0.01}
    return {
        "fee": float(row["withdraw_fee_quantity"] or 0),
        "fee_rate": float(row["withdraw_rate"] or 0),
        "min_withdraw": float(row["withdraw_minimum_quantity"] or 0),
        "fee_min": float(row["withdraw_fee_min"] or 0),
        "fee_max": float(row["withdraw_fee_max"] or "inf"),
    }

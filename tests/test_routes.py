import asyncio
import hashlib
import hmac

import pytest

from rarb.calc import Book, profit
from rarb.config import Config, bybit_key
from rarb.directions import TO_BITHUMB, TO_BYBIT
from rarb.exchanges import AuthError, Exchanges
from rarb.routes import Chain, Route, find, received


def on(name, **kw):
    return Chain(name, True, True, **kw)


def test_only_networks_bithumb_accepts_are_used():
    # BSC가 더 싸지만 빗썸은 Base로만 받는다
    route = find(TO_BITHUMB, [on("BASE_ETH")], [on("BSC", fee=1), on("BASE", fee=20), on("ETH", fee=900)])
    assert route.open and not route.guessed
    assert [c.name for c in route.chains] == ["BASE"]


def test_cheapest_open_network_depends_on_quantity():
    bybit = [on("ETH", fee=9), on("SOL", fee_rate=0.01), Chain("BASE", True, False, fee=1)]
    route = find(TO_BITHUMB, [on("ETH"), on("SOL"), on("BASE_ETH")], bybit)
    assert route.pick(100).name == "SOL"  # 1개 < 9개
    assert route.pick(10_000).name == "ETH"  # 9개 < 100개


def test_to_bybit_uses_bithumb_fee():
    bithumb = [on("ETH", fee=5), on("OP_ETH", fee=0), on("ARB_ETH", fee=1)]
    # 바이비트가 Optimism 입금을 막아 두었으면 무료라도 쓸 수 없다
    route = find(TO_BYBIT, bithumb, [on("ETH", fee=99), Chain("OP", False, True), on("ARBI")])
    assert received(100, route) == 99 and route.pick(100).name == "ARB_ETH"


def test_to_bybit_without_key_assumes_the_worst_network():
    route = find(TO_BYBIT, [on("ETH", fee=5), on("OP_ETH", fee=0)], None)
    assert route.open and route.guessed and received(100, route) == 95
    single = find(TO_BYBIT, [on("CC", fee_rate=0.01)], None)
    assert not single.guessed and received(100, single) == 99


def test_needed_side_depends_on_direction():
    bithumb, bybit = [Chain("ETH", True, False)], [Chain("ETH", False, True, fee=5)]
    assert find(TO_BITHUMB, bithumb, bybit).open
    assert not find(TO_BYBIT, bithumb, bybit).open


def test_closed_route_still_carries_fee_for_records():
    route = find(TO_BITHUMB, [Chain("ETH", False, True)], [on("ETH", fee=5)])
    assert not route.open and route.chains[0].fee == 5


def test_full_names_connect_different_codes():
    bithumb = [on("WLD_ETH", full_name="World Chain", fee=1)]
    route = find(TO_BYBIT, bithumb, [on("WORLD", full_name="Worldchain"), on("NEW", full_name="World Chain")])
    assert route.open and not route.guessed
    near = find(TO_BYBIT, [on("NEARX", full_name="NEAR Protocol")], [on("NR", full_name="Near")])
    assert not near.guessed and near.open


def test_similar_networks_are_not_confused():
    avalanche = [on("AVAX", full_name="Avalanche C-Chain")]
    assert find(TO_BYBIT, avalanche, [on("XAVAX", full_name="Avalanche X-Chain")]).no_common
    # 빗썸 HYPE는 HyperEVM이므로 바이비트의 HYPE(HyperCore)와 다르다
    hype = [on("HYPE", full_name="HyperEVM")]
    assert find(TO_BYBIT, hype, [on("HYPE", full_name="HyperCore")]).no_common
    assert not find(TO_BYBIT, hype, [on("HYPEREVM", full_name="HYPEREVM")]).guessed


def test_no_common_network():
    route = find(TO_BITHUMB, [on("ETH")], [on("BSC")])
    assert route.no_common and not route.open


def test_unknown_names_are_guessed_with_highest_fee():
    route = find(TO_BITHUMB, [on("VAULTA")], [on("EOS", fee=1), on("NEWNET", fee=3), on("BSC", fee=9)])
    assert route.open and route.guessed and received(100, route) == 97


def test_without_key_only_bithumb_matters():
    assert find(TO_BITHUMB, [Chain("ETH", True, False)], None).open
    assert not find(TO_BITHUMB, [Chain("ETH", False, True)], None).open


def test_received_amount():
    def arrives(qty, **kw):
        return received(qty, Route(True, (on("A", **kw),)))

    assert arrives(100, fee=10) == pytest.approx(90)
    # 바이비트 공식: 수수료 = 정액 + (수량 - 정액) * 비율
    assert arrives(100, fee=10, fee_rate=0.1) == pytest.approx(81)
    assert arrives(100, min_withdraw=101) is None
    assert arrives(5, fee=10) is None
    # 빗썸 정률 수수료의 하한과 상한
    assert arrives(100, fee_rate=0.01, fee_min=5) == pytest.approx(95)
    assert arrives(100, fee_rate=0.1, fee_max=2) == pytest.approx(98)
    assert received(100, Route(True)) == 100


def test_withdraw_fee_is_subtracted_by_hand():
    flat = lambda p: Book([(p, 1e12)], [(p, 1e12)])
    cfg = Config(bithumb_fee_pct=0, bybit_fee_pct=0)
    # 10만원 → 100 USDT → 2달러에 50개 → 출금 1개 → 49개를 2100원에 매도 = 102,900원
    args = (flat(2100), flat(2), flat(1000), cfg)
    p = profit(TO_BITHUMB, 100_000, *args, Route(True, (on("ETH", fee=1),)))
    assert p.net_pct == pytest.approx(2.9) and p.gross_pct == pytest.approx(5)
    assert profit(TO_BITHUMB, 100_000, *args, Route(True, (on("ETH", min_withdraw=51),))) is None


def test_to_bybit_fee_by_hand():
    flat = lambda p: Book([(p, 1e12)], [(p, 1e12)])
    cfg = Config(bithumb_fee_pct=0, bybit_fee_pct=0)
    # 10만원 → 2000원에 50개 → 1% 떼고 49.5개 → 2.1달러 = 103.95 USDT → 1000원 = 103,950원
    p = profit(TO_BYBIT, 100_000, flat(2000), flat(2.1), flat(1000), cfg, Route(True, (on("CC", fee_rate=0.01),)))
    assert p.net_pct == pytest.approx(3.95) and p.gross_pct == pytest.approx(5)


class FakeBithumb(Exchanges):
    async def _get(self, url, headers=None, **params):
        def net(name, quantity, rate):
            return {
                "net_name": name, "withdraw_fee_quantity": quantity, "withdraw_rate": rate,
                "withdraw_minimum_quantity": "5", "withdraw_fee_min": None, "withdraw_fee_max": None,
            }

        if url.endswith("/network-info"):
            names = {"ETH": "Ethereum", "OP_ETH": "Optimism", "CC": "Canton"}
            return {"status": "0000", "data": [{"net_type": t, "net_name": n} for t, n in names.items()]}
        if url.endswith("/fee/inout/ALL"):
            return [
                {"currency": "ETH", "networks": [net("Ethereum", "0.005", None), net("Optimism", "0", None)]},
                {"currency": "CC", "networks": [net("Canton", None, "0.01")]},
            ]
        rows = [("ETH", "ETH", 1), ("ETH", "OP_ETH", 0), ("CC", "CC", 1), ("NEW", "NEW", 1)]
        return {"status": "0000", "data": [
            {"currency": c, "net_type": n, "deposit_status": 1, "withdrawal_status": w}
            for c, n, w in rows
        ]}


def test_bithumb_chains_join_status_and_fee():
    chains = asyncio.run(FakeBithumb().bithumb_chains())
    eth, op = chains["ETH"]
    assert (eth.fee, eth.fee_rate, eth.withdraw, eth.min_withdraw) == (0.005, 0, True, 5)
    assert (op.name, op.fee, op.withdraw) == ("OP_ETH", 0, False)
    assert chains["CC"][0].fee_rate == 0.01
    assert chains["NEW"][0].fee_rate == 0.01  # 수수료 정보가 없으면 무료로 보지 않는다


class FakeBybit(Exchanges):
    code = 0

    async def _get(self, url, headers=None, **params):
        if url.endswith("/market/time"):
            return {"retCode": 0, "result": {"timeNano": "1700000000123456789"}}
        self.headers = headers
        chain = {
            "chain": "BASE", "chainDeposit": "1", "chainWithdraw": "1", "withdrawFee": "20",
            "withdrawPercentageFee": "0", "withdrawMin": "40", "chainType": "Base Mainnet",
        }
        no_withdraw = {**chain, "chain": "ETH", "withdrawFee": "", "withdrawMin": ""}
        rows = [{"coin": "TOWNS", "chains": [chain, no_withdraw]}]
        return {"retCode": self.code, "retMsg": "m", "result": {"rows": rows}}


def test_bybit_chains_are_signed_and_parsed():
    api = FakeBybit(("KEY", "SECRET"))
    base, eth = asyncio.run(api.bybit_chains())["TOWNS"]
    assert base == Chain("BASE", True, True, fee=20, fee_rate=0, min_withdraw=40, full_name="Base Mainnet")
    assert not eth.withdraw
    expected = hmac.new(b"SECRET", b"1700000000123KEY10000", hashlib.sha256).hexdigest()
    assert api.headers["X-BAPI-SIGN"] == expected


def test_bad_key_is_reported_as_auth_error():
    api = FakeBybit(("KEY", "SECRET"))
    api.code = 10003
    with pytest.raises(AuthError):
        asyncio.run(api.bybit_chains())


def test_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("BYBIT_API_KEY", raising=False)
    monkeypatch.delenv("BYBIT_API_SECRET", raising=False)
    env = tmp_path / ".env"
    assert bybit_key(env) is None
    env.write_text('# 설명\nBYBIT_API_KEY= abc \nBYBIT_API_SECRET="d=f"\n', encoding="utf-8")
    assert bybit_key(env) == ("abc", "d=f")
    env.write_text("BYBIT_API_KEY=abc\n", encoding="utf-8")
    with pytest.raises(ValueError):
        bybit_key(env)

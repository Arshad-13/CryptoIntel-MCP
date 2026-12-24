from datetime import timedelta
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from cryptointel.config import Settings
from cryptointel.errors import CryptoIntelError, InvalidInput, OrderRejected, ProviderError
from cryptointel.models import Book, Level, Ticker, utcnow
from cryptointel.storage import Storage
from cryptointel.trading.broker import Broker
from cryptointel.trading.ledger import Ledger


class FakeMarket:
    """A book of 1-unit levels, one basis point apart, around a settable price."""

    def __init__(self):
        self.prices = {"BTC": 50_000.0, "ETH": 2_000.0, "USDC": 1.0}
        self.depth, self.age = 100, 0

    async def book(self, pair, limit=20, venue=None):
        price = self._price(pair)
        side = [price * 0.0001 * (i + 1) for i in range(self.depth)]
        return Book(
            venue="binance", pair=str(pair), fetched_at=utcnow() - timedelta(seconds=self.age),
            bids=[Level(price=price - d, quantity=1) for d in side],
            asks=[Level(price=price + d, quantity=1) for d in side],
        )  # fmt: skip

    async def ticker(self, pair, venue=None):
        p = self._price(pair)
        return Ticker(venue="binance", pair=str(pair), fetched_at=utcnow(), last=p, bid=p, ask=p)

    def _price(self, pair):
        if pair.base not in self.prices:
            raise ProviderError("no price")
        return self.prices[pair.base]


def make(path, **overrides):
    config = {"starting_cash": 100_000, "fee_bps": 10, "max_order_usd": 25_000, "max_asset_fraction": 0.25,
              "max_daily_loss_fraction": 0.05, **overrides}  # fmt: skip
    cfg = Settings(data_dir=path, **config)
    storage, market = Storage(cfg.database_path), FakeMarket()
    return Broker(Ledger(storage, cfg.starting_cash), market, cfg), market


@pytest.fixture
def desk(tmp_path):
    broker, market = make(tmp_path)
    yield broker, market
    broker.ledger.storage.close()


async def test_fill_pays_spread_slippage_and_fee(desk):
    broker, _ = desk
    r = await broker.order("BTC", "buy", quantity=0.4)
    assert r.status == "filled" and r.average_price == pytest.approx(50_005)
    assert r.fee_usd == pytest.approx(20.002) and r.slippage_bps == pytest.approx(1)
    p = await broker.portfolio()
    assert p.realized_pnl_usd == 0
    assert p.unrealized_pnl_usd == pytest.approx(-(0.4 * 5 + 20.002))  # spread and fee, nothing else
    assert p.equity_usd == pytest.approx(100_000 + p.total_pnl_usd)


async def test_large_orders_walk_the_book(tmp_path):
    broker, _ = make(tmp_path, max_order_usd=1e9, max_asset_fraction=1)
    r = await broker.order("ETH", "buy", quantity=3)
    assert r.average_price == pytest.approx(2_000.4)  # levels at 2000.2, 2000.4 and 2000.6


async def test_round_trip_realizes_profit_after_fees(desk):
    broker, market = desk
    await broker.order("BTC", "buy", quantity=0.4)
    market.prices["BTC"] = 60_000.0
    r = await broker.order("BTC", "sell", quantity=0.4)
    assert r.realized_pnl_usd == pytest.approx(0.4 * (59_994 * 0.999 - 50_005 * 1.001))
    p = await broker.portfolio()
    assert p.holdings == [] and p.total_pnl_usd == pytest.approx(r.realized_pnl_usd)


async def test_limit_price_and_thin_books(desk):
    broker, market = desk
    with pytest.raises(OrderRejected, match="worse than the limit"):
        await broker.order("BTC", "buy", quantity=0.1, limit_price=49_000)
    market.depth = 2
    r = await broker.order("ETH", "buy", quantity=5)
    assert r.status == "partially_filled" and r.filled_quantity == 2 and "cancelled" in r.notes[0]


async def test_limit_prices_of_tiny_coins_are_not_rounded(desk):
    broker, market = desk
    market.prices["PEPE"], market.depth = 1.5e-8, 1
    assert (await broker.order("PEPE", "buy", quantity=1, limit_price=1.51e-8)).status == "filled"


@pytest.mark.parametrize("kwargs", [
    {"quantity": -1}, {"quantity": 0}, {"quantity": float("nan")}, {"quantity": float("inf")}, {"quantity": 1e-12},
    {"usd_amount": -5}, {"quantity": 1, "usd_amount": 1}, {}, {"quantity": 1, "limit_price": -1},
])  # fmt: skip
async def test_invalid_amounts(desk, kwargs):
    with pytest.raises(InvalidInput):
        await desk[0].order("BTC", "buy", **kwargs)
    assert desk[0].ledger.account().cash == 100_000


async def test_invalid_side_and_quote(desk):
    with pytest.raises(InvalidInput):
        await desk[0].order("BTC", "banana", quantity=1)
    with pytest.raises(InvalidInput, match="dollar pairs"):
        await desk[0].order("ETH/BTC", "buy", quantity=1)


async def test_risk_limits(desk):
    broker, market = desk
    for symbol, amount, message in [("BTC", 26_000, "above the"), ("USDC", 100, "stablecoin")]:
        with pytest.raises(OrderRejected, match=message):
            await broker.order(symbol, "buy", usd_amount=amount)
    await broker.order("BTC", "buy", usd_amount=20_000)
    with pytest.raises(OrderRejected, match="25% of equity"):
        await broker.order("BTC", "buy", usd_amount=10_000)
    market.age = 60
    with pytest.raises(OrderRejected, match="old"):
        await broker.order("ETH", "buy", usd_amount=100)


async def test_daily_loss_blocks_buys_until_tomorrow_but_never_sells(desk):
    broker, market = desk
    await broker.order("BTC", "buy", usd_amount=24_000)
    market.prices["BTC"] = 38_000.0  # about -5.8% of equity, all of it unrealized
    with pytest.raises(OrderRejected, match="Today's loss"):
        await broker.order("ETH", "buy", usd_amount=100)
    assert (await broker.order("BTC", "sell", quantity=0.1)).status == "filled"


async def test_overnight_losses_count_towards_today(desk):
    ledger = desk[0].ledger
    ledger.mark_equity(Decimal(100_000), utcnow() - timedelta(days=1))
    assert ledger.mark_equity(Decimal(90_000)) == 100_000


async def test_unpriced_holding_blocks_buys_and_hides_equity(desk):
    broker, market = desk
    await broker.order("ETH", "buy", quantity=1)
    del market.prices["ETH"]
    with pytest.raises(OrderRejected, match="cannot be valued"):
        await broker.order("BTC", "buy", usd_amount=100)
    p = await broker.portfolio()
    assert p.equity_usd is None and p.total_pnl_usd is None and p.cash_usd > 0


async def test_halt_blocks_buys_only(desk):
    broker, _ = desk
    await broker.order("BTC", "buy", quantity=0.1)
    broker.ledger.set_halted(True)
    with pytest.raises(OrderRejected, match="halted"):
        await broker.order("BTC", "buy", quantity=0.1)
    await broker.order("BTC", "sell", quantity=0.1)


async def test_account_survives_restart_and_is_shared_between_processes(tmp_path):
    first, _ = make(tmp_path)
    second, _ = make(tmp_path)  # e.g. the dashboard, or a second Claude client
    await first.order("BTC", "buy", quantity=0.1)
    assert second.ledger.account() == first.ledger.account()
    await second.order("BTC", "sell", quantity=0.1)
    with pytest.raises(OrderRejected):
        await first.order("BTC", "sell", quantity=0.1)
    first.ledger.storage.close()
    reopened, _ = make(tmp_path)
    assert len(reopened.ledger.orders(10)) == 3


async def test_reset(desk):
    broker, _ = desk
    await broker.order("BTC", "buy", quantity=0.1)
    broker.ledger.reset(Decimal(5_000))
    account = broker.ledger.account()
    assert account.cash == 5_000 and not account.positions and not broker.ledger.orders(10)
    with pytest.raises(InvalidInput):
        broker.ledger.reset(Decimal(-1))


order = st.tuples(
    st.sampled_from(["BTC", "ETH"]), st.sampled_from(["buy", "sell"]),
    st.floats(0.0001, 20), st.floats(0.5, 2),
)  # fmt: skip


@settings(max_examples=60, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(orders=st.lists(order, max_size=12))
async def test_no_order_sequence_creates_money(tmp_path_factory, orders):
    broker, market = make(tmp_path_factory.mktemp("ledger"), max_order_usd=1e9, max_asset_fraction=1)
    for asset, side, quantity, move in orders:
        market.prices[asset] *= move
        before = broker.ledger.account()
        try:
            await broker.order(asset, side, quantity=quantity)
        except CryptoIntelError:
            assert broker.ledger.account() == before
        a = broker.ledger.account()
        basis = sum((p.cost_basis for p in a.positions.values()), Decimal(0))
        assert a.cash >= 0 and all(p.quantity > 0 for p in a.positions.values())
        assert abs(a.cash + basis - a.deposits - a.realized_pnl) < Decimal("1e-12")
        # Trading at an unchanged price can only lose the spread and fees
        equity_before = before.cash + sum(
            p.quantity * Decimal(str(market.prices[p.asset])) for p in before.positions.values()
        )
        equity_after = a.cash + sum(p.quantity * Decimal(str(market.prices[p.asset])) for p in a.positions.values())
        assert equity_after <= equity_before + Decimal("1e-9")
    broker.ledger.storage.close()

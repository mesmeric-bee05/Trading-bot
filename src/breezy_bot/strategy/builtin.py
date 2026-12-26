"""Built-in deterministic strategies. Slow, simple, and explainable by design.

Every strategy:
- uses only information available at bar close (no look-ahead);
- waits for its warmup period before trading;
- emits OrderIntent objects, never venue calls;
- sizes positions with Decimal arithmetic.
"""

from __future__ import annotations

import math
from decimal import ROUND_DOWN, Decimal
from typing import Any, Optional

from ..core import (
    Candle, Fill, OrderIntent, OrderType, Side, Strategy, StrategyState, TimeInForce,
    ZERO, dec, floor_to_step,
)


def _round_price(value: Decimal, tick: Decimal = Decimal("0.01")) -> Decimal:
    return (value / tick).to_integral_value(rounding=ROUND_DOWN) * tick


def _qty_from_notional(notional: Decimal, price: Decimal, step: Decimal) -> Decimal:
    if price <= ZERO:
        return ZERO
    return floor_to_step(notional / price, step)


class BuyAndHoldStrategy(Strategy):
    """Baseline: buy a fixed fraction of equity once, then hold."""

    name = "buy_and_hold"

    def __init__(self, params: Optional[dict[str, Any]] = None) -> None:
        super().__init__(params)
        self.allocation = dec(self._P("allocation", "0.98"))
        self.qty_step = dec(self._P("qty_step", "0.00001"))
        self._bought = False

    def on_bar(self, candle: Candle, state: StrategyState) -> list[OrderIntent]:
        if self._bought or state.equity <= ZERO:
            return []
        qty = _qty_from_notional(state.equity * self.allocation, candle.close, self.qty_step)
        if qty <= ZERO:
            return []
        self._bought = True
        return [OrderIntent(candle.symbol, Side.BUY, qty, OrderType.MARKET,
                            reason="buy_and_hold entry", strategy_id=self.name)]


class VolatilityTargetedTrendStrategy(Strategy):
    """Long-only trend following with volatility-scaled position sizing.

    Signal: fast SMA above slow SMA -> long, else flat.
    Size: notional = equity * min(max_weight, target_vol / realised_vol).
    Exits when the trend turns, or when price falls ``stop_atr_mult`` ATR below entry.
    """

    name = "vol_trend"

    def __init__(self, params: Optional[dict[str, Any]] = None) -> None:
        super().__init__(params)
        self.fast = int(self._P("fast", 20))
        self.slow = int(self._P("slow", 100))
        self.vol_window = int(self._P("vol_window", 24))
        self.target_vol = float(self._P("target_vol", 0.35))
        self.max_weight = dec(self._P("max_weight", "0.5"))
        self.annualization = float(self._P("annualization", 8760))
        self.rebalance_band = dec(self._P("rebalance_band", "0.15"))
        self.stop_atr_mult = float(self._P("stop_atr_mult", 3.0))
        self.atr_window = int(self._P("atr_window", 14))
        self.qty_step = dec(self._P("qty_step", "0.00001"))
        if self.fast >= self.slow:
            raise ValueError("fast must be < slow")
        self._closes: list[float] = []
        self._trs: list[float] = []
        self._prev_close: Optional[Decimal] = None
        self._entry_price: Optional[Decimal] = None
        self._atr: Optional[float] = None
        self._target_weight = ZERO

    def warmup_bars(self) -> int:
        return max(self.slow, self.vol_window + 1, self.atr_window + 1)

    def _update_atr(self, c: Candle) -> None:
        if self._prev_close is None:
            tr = float(c.high - c.low)
        else:
            tr = float(max(c.high - c.low, abs(c.high - self._prev_close),
                           abs(c.low - self._prev_close)))
        self._trs.append(tr)
        if len(self._trs) >= self.atr_window:
            if self._atr is None:
                self._atr = sum(self._trs[-self.atr_window:]) / self.atr_window
            else:
                self._atr = (self._atr * (self.atr_window - 1) + tr) / self.atr_window

    def on_bar(self, candle: Candle, state: StrategyState) -> list[OrderIntent]:
        self._closes.append(float(candle.close))
        self._update_atr(candle)
        self._prev_close = candle.close
        if len(self._closes) < self.warmup_bars():
            return []

        fast_ma = sum(self._closes[-self.fast:]) / self.fast
        slow_ma = sum(self._closes[-self.slow:]) / self.slow
        rets = [
            math.log(self._closes[i] / self._closes[i - 1])
            for i in range(len(self._closes) - self.vol_window, len(self._closes))
            if self._closes[i - 1] > 0 and self._closes[i] > 0
        ]
        if len(rets) < 2:
            return []
        mean_r = sum(rets) / len(rets)
        vol_bar = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1))
        vol_ann = vol_bar * math.sqrt(self.annualization)

        trend_up = fast_ma > slow_ma
        # Stop loss: price closed below entry by more than stop_atr_mult * ATR.
        stop_hit = (
            state.position > ZERO and self._entry_price is not None and self._atr is not None
            and float(candle.close) < float(self._entry_price) - self.stop_atr_mult * self._atr
        )

        if not trend_up or stop_hit or vol_ann <= 0:
            self._target_weight = ZERO
        else:
            w = min(float(self.max_weight), self.target_vol / vol_ann) if vol_ann > 0 else 0.0
            self._target_weight = dec(max(0.0, w))

        target_notional = state.equity * self._target_weight
        target_qty = _qty_from_notional(target_notional, candle.close, self.qty_step)
        current = state.position
        diff = target_qty - current
        intents: list[OrderIntent] = []
        # Rebalance band: ignore small differences to reduce churn.
        if target_qty > ZERO and current == ZERO:
            if target_qty > ZERO:
                intents.append(OrderIntent(candle.symbol, Side.BUY, target_qty, OrderType.MARKET,
                                           reason=f"trend entry w={self._target_weight:.3f}",
                                           strategy_id=self.name))
                self._entry_price = candle.close
        elif target_qty == ZERO and current > ZERO:
            intents.append(OrderIntent(candle.symbol, Side.SELL, current, OrderType.MARKET,
                                       reason="trend exit" if not stop_hit else "atr stop",
                                       strategy_id=self.name, reduce_only=True))
        elif target_qty > ZERO and current > ZERO:
            if abs(diff) > target_qty * self.rebalance_band:
                if diff > ZERO:
                    intents.append(OrderIntent(candle.symbol, Side.BUY, diff, OrderType.MARKET,
                                               reason="vol rebalance up", strategy_id=self.name))
                else:
                    intents.append(OrderIntent(candle.symbol, Side.SELL, -diff, OrderType.MARKET,
                                               reason="vol rebalance down", strategy_id=self.name,
                                               reduce_only=True))
        elif target_qty > ZERO and current == ZERO:
            pass
        elif target_qty > ZERO and current < ZERO:
            intents.append(OrderIntent(candle.symbol, Side.BUY, target_qty - current,
                                       OrderType.MARKET, reason="trend flip long",
                                       strategy_id=self.name))
        return intents


class RegimeTrendStrategy(Strategy):
    """Long-only trend following with a long-term regime filter.

    Entry only when the market is in a broad uptrend (close above the regime
    SMA) and the fast SMA is above the slow SMA. Size scales down when realised
    volatility rises, and is capped at ``max_weight`` so one symbol can never
    dominate the account. Exit on a trend break, a regime break, or an ATR stop.

    Defaults are tuned for daily bars (annualization 365). This strategy is a
    research baseline: passing or failing the promotion gate is decided only by
    ``breezy validate`` on real data.
    """

    name = "regime_trend"

    def __init__(self, params: Optional[dict[str, Any]] = None) -> None:
        super().__init__(params)
        self.fast = int(self._P("fast", 10))
        self.slow = int(self._P("slow", 50))
        self.regime = int(self._P("regime", 100))
        self.vol_window = int(self._P("vol_window", 20))
        self.target_vol = float(self._P("target_vol", 0.18))
        self.max_weight = dec(self._P("max_weight", "0.20"))
        self.annualization = float(self._P("annualization", 365))
        self.rebalance_band = dec(self._P("rebalance_band", "0.25"))
        self.stop_atr_mult = float(self._P("stop_atr_mult", 2.5))
        self.atr_window = int(self._P("atr_window", 14))
        self.qty_step = dec(self._P("qty_step", "0.00001"))
        if self.fast >= self.slow:
            raise ValueError("fast must be < slow")
        self._closes: list[float] = []
        self._trs: list[float] = []
        self._prev_close: Optional[Decimal] = None
        self._entry_price: Optional[Decimal] = None
        self._atr: Optional[float] = None
        self._target_weight = ZERO

    def warmup_bars(self) -> int:
        return max(self.slow, self.regime, self.vol_window + 1, self.atr_window + 1)

    def _update_atr(self, c: Candle) -> None:
        if self._prev_close is None:
            tr = float(c.high - c.low)
        else:
            tr = float(max(c.high - c.low, abs(c.high - self._prev_close),
                           abs(c.low - self._prev_close)))
        self._trs.append(tr)
        if len(self._trs) >= self.atr_window:
            if self._atr is None:
                self._atr = sum(self._trs[-self.atr_window:]) / self.atr_window
            else:
                self._atr = (self._atr * (self.atr_window - 1) + tr) / self.atr_window

    def on_bar(self, candle: Candle, state: StrategyState) -> list[OrderIntent]:
        self._closes.append(float(candle.close))
        self._update_atr(candle)
        self._prev_close = candle.close
        if len(self._closes) < self.warmup_bars():
            return []
        closes = self._closes
        fast_ma = sum(closes[-self.fast:]) / self.fast
        slow_ma = sum(closes[-self.slow:]) / self.slow
        regime_ma = sum(closes[-self.regime:]) / self.regime
        close = closes[-1]
        rets = [
            math.log(closes[i] / closes[i - 1])
            for i in range(len(closes) - self.vol_window, len(closes))
            if closes[i - 1] > 0 and closes[i] > 0
        ]
        if len(rets) < 2:
            return []
        mean_r = sum(rets) / len(rets)
        vol_bar = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1))
        vol_ann = vol_bar * math.sqrt(self.annualization)

        stop_hit = (
            state.position > ZERO and self._entry_price is not None and self._atr is not None
            and close < float(self._entry_price) - self.stop_atr_mult * self._atr
        )
        if not (close > regime_ma and fast_ma > slow_ma) or stop_hit or vol_ann <= 0:
            self._target_weight = ZERO
        else:
            w = min(float(self.max_weight), self.target_vol / vol_ann)
            self._target_weight = dec(max(0.0, w))

        target_qty = _qty_from_notional(
            state.equity * self._target_weight, candle.close, self.qty_step
        )
        current = state.position
        intents: list[OrderIntent] = []
        if target_qty > ZERO and current == ZERO:
            intents.append(OrderIntent(
                candle.symbol, Side.BUY, target_qty, OrderType.MARKET,
                reason=f"trend entry w={self._target_weight:.3f}", strategy_id=self.name,
            ))
            self._entry_price = candle.close
        elif target_qty == ZERO and current > ZERO:
            intents.append(OrderIntent(
                candle.symbol, Side.SELL, current, OrderType.MARKET,
                reason="atr stop" if stop_hit else "trend or regime exit",
                strategy_id=self.name, reduce_only=True,
            ))
            self._entry_price = None
        elif target_qty > ZERO and current > ZERO:
            diff = target_qty - current
            if abs(diff) > target_qty * self.rebalance_band:
                side = Side.BUY if diff > ZERO else Side.SELL
                intents.append(OrderIntent(
                    candle.symbol, side, abs(diff), OrderType.MARKET,
                    reason="volatility rebalance", strategy_id=self.name,
                    reduce_only=side == Side.SELL,
                ))
        return intents


class MeanReversionStrategy(Strategy):
    """Long-only mean reversion on a z-score with a hard time stop."""

    name = "mean_reversion"

    def __init__(self, params: Optional[dict[str, Any]] = None) -> None:
        super().__init__(params)
        self.lookback = int(self._P("lookback", 30))
        self.entry_z = float(self._P("entry_z", 2.0))
        self.exit_z = float(self._P("exit_z", 0.5))
        self.stop_z = float(self._P("stop_z", 4.0))
        self.max_weight = dec(self._P("max_weight", "0.4"))
        self.max_hold_bars = int(self._P("max_hold_bars", 100))
        self.qty_step = dec(self._P("qty_step", "0.00001"))
        self._closes: list[float] = []
        self._bars_held = 0

    def warmup_bars(self) -> int:
        return self.lookback + 1

    def on_bar(self, candle: Candle, state: StrategyState) -> list[OrderIntent]:
        self._closes.append(float(candle.close))
        if len(self._closes) < self.warmup_bars():
            return []
        window = self._closes[-self.lookback:]
        mean = sum(window) / len(window)
        var = sum((x - mean) ** 2 for x in window) / (len(window) - 1)
        std = math.sqrt(var)
        if std <= 0:
            return []
        z = (self._closes[-1] - mean) / std
        intents: list[OrderIntent] = []

        if state.position > ZERO:
            self._bars_held += 1
            exit_signal = z >= -self.exit_z or z < -self.stop_z
            time_stop = self._bars_held >= self.max_hold_bars
            if exit_signal or time_stop:
                reason = "time stop" if time_stop and not exit_signal else (
                    "stop loss" if z < -self.stop_z else "mean reversion exit")
                intents.append(OrderIntent(candle.symbol, Side.SELL, state.position,
                                           OrderType.MARKET, reason=reason,
                                           strategy_id=self.name, reduce_only=True))
                self._bars_held = 0
            return intents

        if state.position == ZERO and z < -self.entry_z and z > -self.stop_z:
            qty = _qty_from_notional(state.equity * self.max_weight, candle.close, self.qty_step)
            if qty > ZERO:
                self._bars_held = 0
                intents.append(OrderIntent(candle.symbol, Side.BUY, qty, OrderType.MARKET,
                                           reason=f"mean reversion entry z={z:.2f}",
                                           strategy_id=self.name))
        return intents


class AvellanedaStoikovStrategy(Strategy):
    """Avellaneda-Stoikov market making in its finite-horizon form.

    Reservation price: r = s - q * gamma * sigma^2 * T
    Half-spread:       delta = gamma * sigma^2 * T / 2 + (1/gamma) * ln(1 + gamma/kappa)
    Quotes: bid = r - delta, ask = r + delta, in price units around mid s.

    sigma is per-bar log-return volatility, T is remaining horizon in bars.
    Quotes are post-only limit orders. Inventory is hard-capped.
    """

    name = "avellaneda_stoikov"

    def __init__(self, params: Optional[dict[str, Any]] = None) -> None:
        super().__init__(params)
        self.gamma = float(self._P("gamma", 0.1))
        self.kappa = float(self._P("kappa", 1.5))
        self.horizon_bars = float(self._P("horizon_bars", 100))
        self.vol_window = int(self._P("vol_window", 100))
        self.order_size_notional = dec(self._P("order_size_notional", "100"))
        self.max_inventory_notional = dec(self._P("max_inventory_notional", "2000"))
        self.min_spread_bps = float(self._P("min_spread_bps", 4.0))
        self.max_spread_bps = float(self._P("max_spread_bps", 200.0))
        self.qty_step = dec(self._P("qty_step", "0.00001"))
        self.tick = dec(self._P("tick", "0.01"))
        self._closes: list[float] = []

    def warmup_bars(self) -> int:
        return self.vol_window + 1

    def on_bar(self, candle: Candle, state: StrategyState) -> list[OrderIntent]:
        self._closes.append(float(candle.close))
        if len(self._closes) < self.warmup_bars():
            return []
        rets = [
            math.log(self._closes[i] / self._closes[i - 1])
            for i in range(len(self._closes) - self.vol_window, len(self._closes))
            if self._closes[i - 1] > 0 and self._closes[i] > 0
        ]
        if len(rets) < 2:
            return []
        mean_r = sum(rets) / len(rets)
        sigma = math.sqrt(sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1))
        if sigma <= 0 or not math.isfinite(sigma):
            return []
        s = float(candle.close)
        q = float(state.position)  # base units
        T = self.horizon_bars  # remaining horizon in bars
        # Convert sigma^2 (per bar) to price^2 using s^2.
        sigma2_price = (sigma * s) ** 2
        reservation = s - q * self.gamma * sigma2_price * T
        delta = self.gamma * sigma2_price * T / 2.0 + (1.0 / self.gamma) * math.log(
            1.0 + self.gamma / self.kappa
        )
        if delta <= 0:
            return []
        half_spread_bps = delta / s * 10_000
        half_spread_bps = max(self.min_spread_bps / 2.0, min(half_spread_bps, self.max_spread_bps / 2.0))
        delta = dec(half_spread_bps) / dec(10_000) * candle.close

        bid = _round_price(dec(reservation) - delta, self.tick)
        ask = _round_price(dec(reservation) + delta, self.tick)
        if bid <= ZERO or ask <= bid:
            return []
        qty = _qty_from_notional(self.order_size_notional, candle.close, self.qty_step)
        if qty <= ZERO:
            return []
        max_inv_qty = _qty_from_notional(self.max_inventory_notional, candle.close, self.qty_step)

        intents: list[OrderIntent] = []
        if state.position < max_inv_qty:
            intents.append(OrderIntent(candle.symbol, Side.BUY, qty, OrderType.LIMIT, price=bid,
                                       time_in_force=TimeInForce.GTC, post_only=True,
                                       reason=f"AS bid r={reservation:.2f} d={delta:.2f}",
                                       strategy_id=self.name))
        if state.position > -max_inv_qty:
            intents.append(OrderIntent(candle.symbol, Side.SELL, qty, OrderType.LIMIT, price=ask,
                                       time_in_force=TimeInForce.GTC, post_only=True,
                                       reason=f"AS ask r={reservation:.2f} d={delta:.2f}",
                                       strategy_id=self.name))
        return intents

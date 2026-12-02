"""DeepDip Ride: tokenized-stock trading bot for stocks-race-24h-20261202-0400.

Strategy (per symbol, long only, 1-minute bars):
  - Deep-dip entry: when the latest close is at least 200 bps below the
    trailing 240-bar high, buy a 25%-of-equity slice.
  - Ride entry: when the trailing 60-bar return is at least +100 bps, buy a
    smaller 8.33%-of-equity slice to catch a running move.
  - Entries only between 08:00 and 21:00 UTC; every open position is flattened
    from 22:00 UTC, so nothing is carried through the quiet overnight hours.
  - Exit: the whole position sells at +80 bps over its average cost, or on an
    80 bps trailing stop from the peak since entry.
  - At most one open position per symbol (four at most), each far under the
    50%-of-equity weight cap; at most 16 orders per reply, one reply per batch.

Wire protocol: the harness sends hello, then one batch per minute, then done.
This bot answers every batch with exactly one reply carrying its orders.
All arithmetic on prices is integer (raw bar units), so two runs on the same
bars produce byte-identical replies. No clock, no network, no environment.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOLS = ("NVDAX", "QQQX", "SPYX", "TSLAX")
LOOKBACK_BARS = 240          # rolling-high window for the deep-dip entry
RIDE_BARS = 60               # trailing window for the ride entry
DEEP_DROP_BPS = 200          # buy the dip this far under the rolling high
RIDE_RETURN_BPS = 100        # ride entry: 60-bar return at least this far up
TAKE_PROFIT_BPS = 80         # sell the whole position this far over avg cost
TRAIL_BPS = 80               # trailing stop from the peak since entry
DEEP_SLICE_BPS = 2500        # deep slice: 25% of equity
RIDE_SLICE_BPS = 833         # ride slice: 8.33% of equity
MIN_NOTIONAL = 25_000_000    # smallest buy: 25 USDC, in micro-USDC
MAX_SLIPPAGE_BPS = 200       # reject a fill more than 2% past the latest close
ENTER_HOUR_LO = 8            # entries only from 08:00 UTC ...
ENTER_HOUR_HI = 21           # ... through 21:00 UTC
FLATTEN_HOUR = 22            # flatten everything from 22:00 UTC
BPS = 10_000

# Raw closes per symbol, oldest first; peak close since entry, per symbol.
closes = {s: [] for s in SYMBOLS}
peak = {}


def _drop_bps(high, cur):
    """Bps the close sits under a higher price (integer, 0 when not under)."""
    return (high - cur) * BPS // high if high > 0 else 0


def _ret_bps(then, now):
    """Bps return from one raw price to another (integer, may be negative)."""
    return (now - then) * BPS // then if then > 0 else 0


def _avg_cost_price(holding):
    """Average cost of a holding as a raw price (price_scale 7, qty_scale 8)."""
    if holding.qty <= 0:
        return 0
    return holding.cost * 10 ** 9 // holding.qty


def on_batch(state, batch):
    """Decide this batch's orders from the bars it carries, then reply once."""
    if state.warming_up:
        return []
    for bar in batch["bars"]:
        sym = bar["symbol"]
        if sym in closes:
            closes[sym].append(int(bar["c"]))
    hour = (batch["t"] // 3_600_000) % 24
    orders = []
    # Exits first: take profit, trailing stop, or the 22:00 UTC flatten.
    for sym, holding in list(state.positions.items()):
        hist = closes.get(sym)
        if not hist:
            continue
        cur = hist[-1]
        avg = _avg_cost_price(holding)
        pk = peak.get(sym, cur)
        if cur > pk:
            peak[sym] = cur
            pk = cur
        gain = _ret_bps(avg, cur)
        draw = _drop_bps(pk, cur)
        if gain >= TAKE_PROFIT_BPS or draw >= TRAIL_BPS or hour >= FLATTEN_HOUR:
            orders.append({"side": "sell", "symbol": sym, "qty": holding.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            peak.pop(sym, None)
    sold = {o["symbol"] for o in orders}
    # Entries: flat symbols only, inside the 08:00-21:00 UTC entry hours.
    if ENTER_HOUR_LO <= hour <= ENTER_HOUR_HI:
        wants = []
        for sym in SYMBOLS:
            if sym in state.positions or sym in sold:
                continue
            hist = closes[sym]
            if len(hist) <= LOOKBACK_BARS:
                continue
            cur = hist[-1]
            high = max(hist[-LOOKBACK_BARS:])
            deep = _drop_bps(high, cur) >= DEEP_DROP_BPS
            ride = len(hist) > RIDE_BARS and _ret_bps(hist[-1 - RIDE_BARS], cur) >= RIDE_RETURN_BPS
            if deep:
                wants.append((sym, state.equity * DEEP_SLICE_BPS // BPS))
            elif ride:
                wants.append((sym, state.equity * RIDE_SLICE_BPS // BPS))
        # A reply's buys together may spend at most the cash on hand; a sell's
        # proceeds never fund a buy of the same reply, so scale to cash first.
        total = sum(n for _, n in wants)
        cash = state.cash
        for sym, notional in wants:
            if total > cash and total > 0:
                notional = notional * cash // total
            room = state.weight_room(sym)
            if room > 0 and notional > room:
                notional = room
            if notional >= MIN_NOTIONAL:
                orders.append({"side": "buy", "symbol": sym,
                               "notional_quote_units": notional,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                peak[sym] = closes[sym][-1]
    return orders


makefun_bars.run(on_batch)

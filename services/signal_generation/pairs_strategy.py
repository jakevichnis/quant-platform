# services/signal_generation/pairs_strategy.py
import time
import uuid

import numpy as np

from services.signal_generation import signal_generation_pb2 as pb
from services.signal_generation.cointegration import hedge_ratio, spread, check_pair
from services.signal_generation.spread_zscore import zscore
from services.signal_generation.strategy_base import Strategy


def decide(z, position, entry=2.0, exit_=0.5):
    """position is None, "SHORT_SPREAD", or "LONG_SPREAD". Returns an action string."""
    if position is None:
        if z > entry:               # spread stretched UP: A overpriced vs B, bet it falls
            return "OPEN_SHORT_SPREAD"
        if z < -entry:              # spread stretched DOWN: A underpriced vs B, bet it rises
            return "OPEN_LONG_SPREAD"
        return "HOLD"
    # We're already in a trade: close only once the spread is back near normal.
    if abs(z) < exit_:              # FIXED: was `>`, which closed the trade immediately
        return "CLOSE"
    return "HOLD"


class PairsStrategy(Strategy):
    strategy_id = "pairs_v1"

    def __init__(self, symbol_a, symbol_b, window=60):
        self.symbol_a = symbol_a
        self.symbol_b = symbol_b
        self.window = window
        self.last = {}              # latest price seen per symbol
        self.history_a = []         # rolling prices for A
        self.history_b = []         # rolling prices for B
        self.position = None        # None, "SHORT_SPREAD", or "LONG_SPREAD"
        self.trade_id = None        # id shared by both legs of the CURRENT trade
        self.fresh = set()          # symbols that updated since the last history row

    def on_tick(self, tick):
        # 1. Remember the newest price for whichever symbol this tick is about.
        self.last[tick.symbol] = tick.last
        self.fresh.add(tick.symbol)             # mark this symbol as updated
        
        if self.symbol_a not in self.last or self.symbol_b not in self.last:
            return []

        if len(self.fresh) < 2:                 # wait until BOTH have a new price
            return []
        self.fresh.clear()                      # start the next row fresh

        # 2. Can't compute a spread until we've seen both symbols at least once.
        if self.symbol_a not in self.last or self.symbol_b not in self.last:
            return []

        # 3. Record a paired observation, then trim so history never exceeds `window`.
        self.history_a.append(self.last[self.symbol_a])
        self.history_b.append(self.last[self.symbol_b])
        self.history_a = self.history_a[-self.window:]
        self.history_b = self.history_b[-self.window:]

        # 4. Not enough data yet for a meaningful z-score.
        if len(self.history_a) < self.window:
            return []

        a = np.array(self.history_a)
        b = np.array(self.history_b)

        # 5. Do the math FIRST (before any gate), because CLOSE needs ratio too.
        is_real, _p_value = check_pair(a, b)    # is the "leash" statistically real?
        ratio = hedge_ratio(a, b)               # how many B per 1 A
        z = zscore(spread(a, b, ratio))         # how stretched is the spread right now
        action = decide(z, self.position)

        # 6. Cointegration gate:
        #    - If we're in a trade and the relationship broke, get out (force CLOSE).
        #    - If we're flat and the relationship isn't real, don't open anything.
        if self.position is not None and not is_real:
            action = "CLOSE"
        elif action.startswith("OPEN") and not is_real:
            return []

        # 7. Nothing to do.
        if action == "HOLD":
            return []

        # 8. Build the two-leg intents, then update our state.
        if action == "OPEN_SHORT_SPREAD":
            self.trade_id = uuid.uuid4().hex            # new trade, new id
            self.position = "SHORT_SPREAD"
            dir_a, dir_b = pb.SHORT, pb.LONG            # short A, long B
        elif action == "OPEN_LONG_SPREAD":
            self.trade_id = uuid.uuid4().hex
            self.position = "LONG_SPREAD"
            dir_a, dir_b = pb.LONG, pb.SHORT            # long A, short B
        else:  # "CLOSE"
            self.position = None
            dir_a, dir_b = pb.FLAT, pb.FLAT             # exit both legs

        intents = self._make_intents(dir_a, dir_b, ratio, z)

        if action == "CLOSE":
            self.trade_id = None   # clear only AFTER the intents used the old id
        return intents

    def _make_intents(self, dir_a, dir_b, ratio, z):
        """Two PositionIntents (one per leg) that share trade_id, label, and hedge ratio."""
        now_ms = int(time.time() * 1000)
        label = f"{self.symbol_a}-{self.symbol_b}"
        confidence = min(abs(z) / 4.0, 1.0)             # |z| of 4+ = full confidence

        leg_a = pb.PositionIntent(
            symbol=self.symbol_a,
            direction=dir_a,
            size_hint=1.0,                              # 1 unit of A...
            confidence=confidence,
            strategy_id=self.strategy_id,
            timestamp_ms=now_ms,
            pairs_label=label,
            trade_id=self.trade_id,
            hedge_ratio=ratio,
        )
        leg_b = pb.PositionIntent(
            symbol=self.symbol_b,
            direction=dir_b,
            size_hint=ratio,                            # ...vs `ratio` units of B
            confidence=confidence,
            strategy_id=self.strategy_id,
            timestamp_ms=now_ms,
            pairs_label=label,
            trade_id=self.trade_id,
            hedge_ratio=ratio,
        )
        return [leg_a, leg_b]
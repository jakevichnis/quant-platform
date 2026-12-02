# tests/test_pairs_strategy.py
from types import SimpleNamespace

import numpy as np

from services.signal_generation import pairs_strategy
from services.signal_generation import signal_generation_pb2 as pb
from services.signal_generation.pairs_strategy import PairsStrategy, decide


def make_tick(symbol, price):
    """A fake tick: just an object with .symbol and .last, like the real one."""
    return SimpleNamespace(symbol=symbol, last=price)


def feed_pair(strategy, ko_prices, pep_prices):
    """Send KO then PEP for each step. Returns ALL intents produced along the way."""
    out = []
    for ko, pep in zip(ko_prices, pep_prices):
        out += strategy.on_tick(make_tick("KO", float(ko)))
        out += strategy.on_tick(make_tick("PEP", float(pep)))
    return out


def always_real(a, b):
    """Stand-in for check_pair: 'yes, the leash is real'. Keeps these tests about
    OUR logic, not statsmodels (whose p-value moves around on small fake data)."""
    return True, 0.01


def make_fake_pair(n=59, seed=1):
    """KO random-walks; PEP is ~2.8x KO plus a little noise. A real 'leash'."""
    rng = np.random.default_rng(seed)
    ko = np.cumsum(rng.normal(size=n)) + 60
    pep = 2.8 * ko + rng.normal(scale=0.3, size=n)
    return ko, pep


# ---------- decide(): the rules ----------

def test_high_z_opens_short_spread():
    assert decide(3.0, None) == "OPEN_SHORT_SPREAD"

def test_low_z_opens_long_spread():
    assert decide(-3.0, None) == "OPEN_LONG_SPREAD"

def test_small_z_holds_when_flat():
    assert decide(1.0, None) == "HOLD"

def test_near_zero_closes_short_spread():
    assert decide(0.1, "SHORT_SPREAD") == "CLOSE"

def test_near_zero_closes_long_spread():
    assert decide(-0.1, "LONG_SPREAD") == "CLOSE"

def test_still_stretched_holds_open_trade():
    assert decide(3.0, "SHORT_SPREAD") == "HOLD"


# ---------- on_tick(): data handling ----------

def test_no_intents_with_only_one_symbol():
    s = PairsStrategy("KO", "PEP")
    assert s.on_tick(make_tick("KO", 60.0)) == []

def test_no_intents_before_window_fills():
    s = PairsStrategy("KO", "PEP")
    s.on_tick(make_tick("KO", 60.0))
    assert s.on_tick(make_tick("PEP", 168.0)) == []

def test_history_b_stores_the_second_symbol():
    s = PairsStrategy("KO", "PEP")
    s.on_tick(make_tick("KO", 60.0))
    s.on_tick(make_tick("PEP", 168.0))
    assert s.history_b == [168.0]

def test_history_never_grows_past_window(monkeypatch):
    monkeypatch.setattr(pairs_strategy, "check_pair", always_real)
    s = PairsStrategy("KO", "PEP", window=10)
    for i in range(50):
        s.on_tick(make_tick("KO", 60.0 + i))
        s.on_tick(make_tick("PEP", 168.0 + 2.8 * i))
    assert len(s.history_a) == 10
    assert len(s.history_b) == 10


# ---------- on_tick(): signals ----------

def test_ko_spike_opens_short_spread_with_two_legs(monkeypatch):
    monkeypatch.setattr(pairs_strategy, "check_pair", always_real)
    ko, pep = make_fake_pair()
    s = PairsStrategy("KO", "PEP", window=60)
    feed_pair(s, ko, pep)                         # normal behavior, no trade yet
    assert s.position is None

    s.on_tick(make_tick("PEP", float(pep[-1])))   # one more normal PEP tick
    intents = s.on_tick(make_tick("KO", float(ko[-1]) + 20))   # KO (A) spikes UP

    assert len(intents) == 2
    leg_a, leg_b = intents
    assert leg_a.symbol == "KO" and leg_b.symbol == "PEP"
    assert leg_a.direction == pb.SHORT            # short the spread = short A...
    assert leg_b.direction == pb.LONG             # ...and long B
    assert leg_a.trade_id == leg_b.trade_id != ""
    assert leg_a.pairs_label == "KO-PEP"
    assert s.position == "SHORT_SPREAD"


def test_pep_spike_opens_long_spread(monkeypatch):
    monkeypatch.setattr(pairs_strategy, "check_pair", always_real)
    ko, pep = make_fake_pair()
    s = PairsStrategy("KO", "PEP", window=60)
    feed_pair(s, ko, pep)
    s.on_tick(make_tick("KO", float(ko[-1])))
    intents = s.on_tick(make_tick("PEP", float(pep[-1]) + 20))   # PEP (B) spikes UP

    assert [i.direction for i in intents] == [pb.LONG, pb.SHORT]  # long A, short B
    assert s.position == "LONG_SPREAD"


def test_broken_relationship_forces_close_with_same_trade_id(monkeypatch):
    s = PairsStrategy("KO", "PEP", window=5)
    s.position = "SHORT_SPREAD"
    s.trade_id = "abc123"
    # Pretend the cointegration check now fails:
    monkeypatch.setattr(pairs_strategy, "check_pair", lambda a, b: (False, 0.9))
    ko, pep = make_fake_pair(n=6)
    intents = feed_pair(s, ko, pep)
    assert len(intents) == 2                      # exactly one close, two legs
    assert all(i.direction == pb.FLAT for i in intents)
    assert all(i.trade_id == "abc123" for i in intents)
    assert s.position is None

def test_no_new_trade_when_pair_is_not_real(monkeypatch):
    ko, pep = make_fake_pair()
    s = PairsStrategy("KO", "PEP", window=60)
    feed_pair(s, ko, pep)
    monkeypatch.setattr(pairs_strategy, "check_pair", lambda a, b: (False, 0.9))
    s.on_tick(make_tick("PEP", float(pep[-1])))
    assert s.on_tick(make_tick("KO", float(ko[-1]) + 20)) == []
    assert s.position is None


def test_history_gets_one_row_per_pair_of_updates():
    s = PairsStrategy("KO", "PEP")
    s.on_tick(make_tick("KO", 60.0))
    s.on_tick(make_tick("KO", 61.0))      # KO updated twice, PEP not yet: no new row
    s.on_tick(make_tick("PEP", 168.0))    # now both are fresh: exactly one row
    assert s.history_a == [61.0]
    assert s.history_b == [168.0]
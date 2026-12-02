# tests/test_signal_server.py
import numpy as np
import grpc

from services.signal_generation import pairs_strategy
from services.signal_generation import server as sg
from services.signal_generation.server import pb, pb_grpc, di_pb
from services.signal_generation.pairs_strategy import PairsStrategy


def always_real(a, b):
    return True, 0.01


def make_updates(spike=True):
    """Fake Data Ingestion stream: a snapshot, then ticks. KO jumps at the end."""
    rng = np.random.default_rng(1)      # same quiet fake pair as test_pairs_strategy.py
    ko = np.cumsum(rng.normal(size=59)) + 60
    pep = 2.8 * ko + rng.normal(scale=0.3, size=59)
    snap = di_pb.MarketDataUpdate(snapshot=di_pb.Snapshot(ticks=[
        di_pb.Tick(symbol="KO", last=float(ko[0])),
        di_pb.Tick(symbol="PEP", last=float(pep[0]))]))
    updates = [snap]
    for k, p in zip(ko[1:], pep[1:]):
        updates.append(di_pb.MarketDataUpdate(tick=di_pb.Tick(symbol="KO", last=float(k))))
        updates.append(di_pb.MarketDataUpdate(tick=di_pb.Tick(symbol="PEP", last=float(p))))
    if spike:
        updates.append(di_pb.MarketDataUpdate(tick=di_pb.Tick(symbol="PEP", last=float(pep[-1]))))
        updates.append(di_pb.MarketDataUpdate(tick=di_pb.Tick(symbol="KO", last=float(ko[-1]) + 20)))
    return updates


def make_servicer(updates):
    return sg.SignalGenerationServicer(
        strategy_factory=lambda: PairsStrategy("KO", "PEP", window=60),
        tick_source=lambda symbols: iter(updates))


def test_stream_emits_two_leg_intents_on_spike(monkeypatch):
    monkeypatch.setattr(pairs_strategy, "check_pair", always_real)
    servicer = make_servicer(make_updates())
    intents = list(servicer.StreamIntents(pb.StreamRequest(), context=None))
    assert len(intents) == 2
    assert {i.symbol for i in intents} == {"KO", "PEP"}
    assert intents[0].trade_id == intents[1].trade_id


def test_stream_is_silent_without_a_spike(monkeypatch):
    monkeypatch.setattr(pairs_strategy, "check_pair", always_real)
    servicer = make_servicer(make_updates(spike=False))
    assert list(servicer.StreamIntents(pb.StreamRequest(), context=None)) == []


def test_unknown_strategy_id_gets_nothing(monkeypatch):
    monkeypatch.setattr(pairs_strategy, "check_pair", always_real)
    servicer = make_servicer(make_updates())
    req = pb.StreamRequest(strategy_ids=["some_other_strategy"])
    assert list(servicer.StreamIntents(req, context=None)) == []


def test_end_to_end_over_real_grpc(monkeypatch):
    monkeypatch.setattr(pairs_strategy, "check_pair", always_real)
    server, port = sg.serve(
        port=0,
        strategy_factory=lambda: PairsStrategy("KO", "PEP", window=60),
        tick_source=lambda symbols: iter(make_updates()))
    try:
        with grpc.insecure_channel(f"localhost:{port}") as channel:
            stub = pb_grpc.SignalGenerationStub(channel)
            intents = list(stub.StreamIntents(pb.StreamRequest()))
        assert len(intents) == 2
    finally:
        server.stop(0)
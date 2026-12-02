# services/signal_generation/server.py
import os
import sys
from concurrent import futures

import grpc

from services.common.logging_setup import get_logger
from services.signal_generation import signal_generation_pb2 as pb
from services.signal_generation.pairs_strategy import PairsStrategy

# The generated *_pb2_grpc.py files import their sibling by bare name
# ("import signal_generation_pb2"). We already loaded that module under its
# package name above, so register it under the bare name too. Without this,
# Python would load the same .proto twice and protobuf would crash with a
# "duplicate file name" error.
sys.modules.setdefault("signal_generation_pb2", pb)
sys.path.insert(0, os.path.dirname(__file__))
import signal_generation_pb2_grpc as pb_grpc  # noqa: E402

# Data Ingestion's generated files live in a different folder, so put it on the path.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "data_ingestion"))
import data_ingestion_pb2 as di_pb  # noqa: E402
import data_ingestion_pb2_grpc as di_grpc  # noqa: E402

log = get_logger("signal_generation")

PORT = 50052                         # Data Ingestion uses 50051
DATA_INGESTION_ADDRESS = "localhost:50051"


def grpc_tick_source(symbols, address=DATA_INGESTION_ADDRESS):
    """Default tick source: subscribe to the Data Ingestion service over gRPC.
    Yields MarketDataUpdate messages (one snapshot, then single ticks)."""
    with grpc.insecure_channel(address) as channel:
        stub = di_grpc.DataIngestionStub(channel)
        yield from stub.Subscribe(di_pb.SubscribeRequest(symbols=symbols))


def default_strategy_factory():
    return PairsStrategy("KO", "PEP", window=60)


class SignalGenerationServicer(pb_grpc.SignalGenerationServicer):
    def __init__(self, strategy_factory=default_strategy_factory,
                 tick_source=grpc_tick_source, symbols=("KO", "PEP")):
        # Both are injected so tests can swap in fakes (same trick as Data Ingestion).
        self.strategy_factory = strategy_factory
        self.tick_source = tick_source
        self.symbols = list(symbols)

    def StreamIntents(self, request, context):
        # Each caller gets its OWN strategy instance, so each stream has its own
        # price history and position state.
        strategy = self.strategy_factory()

        # Empty strategy_ids means "all strategies". Otherwise only serve if asked for.
        if request.strategy_ids and strategy.strategy_id not in request.strategy_ids:
            return

        log.info("StreamIntents started for %s", strategy.strategy_id)
        for update in self.tick_source(self.symbols):
            # A stream message is either the initial snapshot or one tick.
            if update.WhichOneof("payload") == "snapshot":
                ticks = update.snapshot.ticks
            else:
                ticks = [update.tick]
            for tick in ticks:
                for intent in strategy.on_tick(tick):
                    log.info("Intent: %s %s %s", intent.symbol,
                             pb.Direction.Name(intent.direction), intent.trade_id)
                    yield intent


def serve(port=PORT, **servicer_kwargs):
    server = grpc.server(futures.ThreadPoolExecutor(max_workers=4))
    pb_grpc.add_SignalGenerationServicer_to_server(
        SignalGenerationServicer(**servicer_kwargs), server)
    bound = server.add_insecure_port(f"[::]:{port}")
    server.start()
    return server, bound


if __name__ == "__main__":
    server, bound = serve()
    log.info("Signal Generation listening on port %s", bound)
    server.wait_for_termination()
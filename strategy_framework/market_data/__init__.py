"""Stream-fed market-data view and MarketDataProtocol adapter."""

from strategy_framework.market_data.stream_view import (
    MarketDataStreamView,
    StaleMarketDataError,
    StreamViewMarketData,
)

__all__ = ["MarketDataStreamView", "StaleMarketDataError", "StreamViewMarketData"]

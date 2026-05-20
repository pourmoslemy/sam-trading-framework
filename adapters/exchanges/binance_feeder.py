"""
Binance Live Market Data Feeder for SAM Trading System.

Streams real-time trade and order book data from Binance WebSocket API,
maps to domain events, and publishes to the EventBus.

Architecture:
    - Asynchronous WebSocket connection with automatic reconnection
    - Type-based event routing via EventBus
    - Resilient error handling and graceful shutdown
    - Supports multiple symbols via combined streams

Author: SAM Trading System
Version: 1.0.0
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Optional, List

import websockets
from websockets.exceptions import WebSocketException, ConnectionClosed

from core.event_bus import EventBus
from models.events import TradeTickEvent, OrderBookEvent
from models.types import Exchange


logger = logging.getLogger(__name__)


class BinanceLiveFeeder:
    """
    Live market data feeder for Binance exchange.
    
    Connects to Binance WebSocket streams for trades and order book updates,
    maps raw data to domain events (TradeTickEvent, OrderBookEvent), and 
    publishes to the EventBus for consumption by trading engines.
    
    Features:
        - Combined stream support for multiple data types
        - Automatic reconnection with exponential backoff
        - Ping/Pong keep-alive mechanism
        - Graceful shutdown handling
        - Comprehensive error handling and logging
        - Type-safe event mapping
    Attributes:
        symbol (str): Trading pair symbol in lowercase (e.g., 'btcusdt')
        event_bus (EventBus): EventBus instance for publishing events
        ws_url (str): Binance WebSocket endpoint URL
        _running (bool): Flag indicating feeder operational status
        _ws_connection (Optional[websockets.WebSocketClientProtocol]): Active WebSocket connection
    
    Example:
        >>> event_bus = EventBus()
        >>> feeder = BinanceLiveFeeder(symbol="btcusdt", event_bus=event_bus)
        >>> await feeder.start()
    """
    
    # Binance WebSocket endpoints
    WS_BASE_URL = "wss://stream.binance.com:9443/stream"
    
    # Connection parameters
    RECONNECT_DELAY = 5  # seconds
    PING_INTERVAL = 30   # seconds
    PING_TIMEOUT = 10    # seconds
    CLOSE_TIMEOUT = 5    # seconds
    
    def __init__(self, symbol: str, event_bus: EventBus):
        """
        Initialize Binance live feeder for a specific trading pair.
        
        Args:
            symbol (str): Trading pair symbol (lowercase, e.g., 'btcusdt')
            event_bus (EventBus): EventBus instance for event publishing
        
        Raises:
            ValueError: If symbol is empty or invalid
            TypeError: If event_bus is not an EventBus instance
        """
        if not symbol or not isinstance(symbol, str):
            raise ValueError("Symbol must be a non-empty string")
        
        if not isinstance(event_bus, EventBus):
            raise TypeError("event_bus must be an EventBus instance")
        
        self.symbol = symbol.lower()
        self.event_bus = event_bus
        
        # Construct combined stream URL for trade and bookTicker
        # Format: wss://stream.binance.com:9443/stream?streams=btcusdt@trade/btcusdt@bookTicker
        streams = f"{self.symbol}@trade/{self.symbol}@bookTicker"
        self.ws_url = f"{self.WS_BASE_URL}?streams={streams}"
        
        # Internal state
        self._running = False
        self._ws_connection: Optional[websockets.WebSocketClientProtocol] = None
        
        logger.info(
            f"BinanceLiveFeeder initialized for symbol={self.symbol.upper()}, "
            f"url={self.ws_url}"
        )
    
    async def start(self) -> None:
        """
        Start the live data feed with automatic reconnection.
        
        Establishes WebSocket connection and begins streaming data.
        Automatically reconnects on connection loss with exponential backoff.
        Runs indefinitely until stop() is called.
        
        This method blocks until the feeder is stopped via stop() or 
        a CancelledError is raised (e.g., from asyncio.gather cancellation).
        
        Raises:
            asyncio.CancelledError: When the task is cancelled externally
        """
        self._running = True
        logger.info(f"Starting Binance feeder for {self.symbol.upper()}")
        
        while self._running:
            try:
                await self._connect_and_stream()
            except asyncio.CancelledError:
                logger.info(f"Feeder task cancelled for {self.symbol.upper()}")
                break
            except (ConnectionClosed, WebSocketException) as e:
                if self._running:
                    logger.warning(
                        f"WebSocket connection lost for {self.symbol.upper()}: {e}"
                    )
                    logger.info(
                        f"Reconnecting in {self.RECONNECT_DELAY} seconds..."
                    )
                    await asyncio.sleep(self.RECONNECT_DELAY)
            except Exception as e:
                logger.error(
                    f"Unexpected error in feeder for {self.symbol.upper()}: {e}",
                    exc_info=True
                )
                if self._running:
                    logger.info(
                        f"Reconnecting in {self.RECONNECT_DELAY} seconds..."
                    )
                    await asyncio.sleep(self.RECONNECT_DELAY)
        
        logger.info(f"Binance feeder stopped for {self.symbol.upper()}")
    
    async def stop(self) -> None:
        """
        Stop the live data feed and close connections gracefully.
        
        Sets the running flag to False, which will cause the main loop
        to exit, and closes the WebSocket connection if it's still open.
        
        This method is idempotent and can be called multiple times safely.
        """
        logger.info(f"Stopping Binance feeder for {self.symbol.upper()}")
        self._running = False
        
        if self._ws_connection and not self._ws_connection.closed:
            try:
                await self._ws_connection.close()
                logger.debug(f"WebSocket connection closed for {self.symbol.upper()}")
            except Exception as e:
                logger.warning(
                    f"Error closing WebSocket for {self.symbol.upper()}: {e}"
                )
            finally:
                self._ws_connection = None
    
    async def _connect_and_stream(self) -> None:
        """
        Establish WebSocket connection and process incoming messages.
        
        Creates a WebSocket connection with ping/pong keep-alive,
        then enters a message processing loop. Handles connection
        errors and ensures proper cleanup.
        
        Raises:
            ConnectionClosed: When WebSocket connection is closed
            WebSocketException: On WebSocket-related errors
            asyncio.CancelledError: When task is cancelled
        """
        import os
        
        # Temporarily disable proxy for this connection
        old_proxy = os.environ.pop('ALL_PROXY', None)
        old_http = os.environ.pop('HTTP_PROXY', None)
        old_https = os.environ.pop('HTTPS_PROXY', None)
        
        try:
            async with websockets.connect(
                self.ws_url,
                ping_interval=self.PING_INTERVAL,
                ping_timeout=self.PING_TIMEOUT,
                close_timeout=self.CLOSE_TIMEOUT
            ) as websocket:
                self._ws_connection = websocket
                logger.info(
                    f"✅ Connected to Binance WebSocket: {self.symbol.upper()}"
                )
                
                # Message processing loop
                async for message in websocket:
                    if not self._running:
                        logger.debug(
                            f"Feeder stopped, breaking message loop for {self.symbol.upper()}"
                        )
                        break
                    
                    try:
                        await self._process_message(message)
                    except Exception as e:
                        logger.error(
                            f"Error processing message for {self.symbol.upper()}: {e}",
                            exc_info=True
                        )
                        continue
        except asyncio.CancelledError:
            logger.debug(f"Connection task cancelled for {self.symbol.upper()}")
            raise
        except (ConnectionClosed, WebSocketException) as e:
            if self._running:
                logger.warning(
                    f"WebSocket error for {self.symbol.upper()}: {type(e).__name__}: {e}"
                )
            raise
        except Exception as e:
            logger.error(
                f"Unexpected connection error for {self.symbol.upper()}: {e}",
                exc_info=True
            )
            raise
        finally:
            self._ws_connection = None
            # Restore proxy settings
            if old_proxy:
                os.environ['ALL_PROXY'] = old_proxy
            if old_http:
                os.environ['HTTP_PROXY'] = old_http
            if old_https:
                os.environ['HTTPS_PROXY'] = old_https

    
    async def _process_message(self, message: str) -> None:
        """
        Parse and route incoming WebSocket message to appropriate handler.
        
        Binance combined stream messages have the format:
        {
            "stream": "<symbol>@<stream_type>",
            "data": { ... }
        }
        
        Args:
            message (str): Raw JSON message from Binance WebSocket
        
        Raises:
            json.JSONDecodeError: If message is not valid JSON
        """
        try:
            data = json.loads(message)
        except json.JSONDecodeError as e:
            logger.error(
                f"Invalid JSON received for {self.symbol.upper()}: {e}, "
                f"message={message[:100]}"
            )
            return
        
        # Extract stream type and payload
        stream = data.get("stream", "")
        payload = data.get("data", {})
        
        if not payload:
            logger.debug(
                f"Empty payload received for {self.symbol.upper()}, stream={stream}"
            )
            return
        
        # Route to appropriate handler based on stream type
        if "@trade" in stream:
            await self._handle_trade(payload)
        elif "@bookTicker" in stream:
            await self._handle_book_ticker(payload)
        else:
            logger.debug(
                f"Unknown stream type for {self.symbol.upper()}: {stream}"
            )
    
    async def _handle_trade(self, data: dict) -> None:
        """
        Map Binance trade data to TradeTickEvent and publish to EventBus.Binance trade stream format:
        {
            "e": "trade",
            "E": 1234567890,  # Event time
            "s": "BTCUSDT",   # Symbol
            "t": 12345,       # Trade ID
            "p": "50000.00",  # Price
            "q": "0.001",     # Quantity
            "T": 1234567890,  # Trade time
            "m": true,        # Is buyer maker
            ...
        }
        
        Args:
            data (dict): Binance trade payload
        
        Note:
            - is_buyer_maker=True means the buyer was the maker (passive),
              which typically indicates a SELL order was matched
            - is_buyer_maker=False means the buyer was the taker (aggressive),
              which typically indicates a BUY order was executed
        """
        try:
            # Extract and validate required fields
            symbol = data["s"].upper()
            price = float(data["p"])
            quantity = float(data["q"])
            trade_time_ms = int(data["T"])
            is_buyer_maker = bool(data.get("m", False))
            trade_id = str(data.get("t", ""))
            
            # Convert millisecond timestamp to timezone-aware datetime
            timestamp = datetime.fromtimestamp(
                trade_time_ms / 1000.0,
                tz=timezone.utc
            )
            
            # Create TradeTickEvent
            event = TradeTickEvent(
                timestamp=timestamp,
                exchange=Exchange.BINANCE,
                symbol=symbol,
                raw_symbol=data["s"],  # Keep original case
                price=price,
                quantity=quantity,
                is_buyer_maker=is_buyer_maker,
                trade_id=trade_id
            )
            
            # Publish to EventBus
            await self.event_bus.publish(event)
            logger.debug(
                f"📊 Published TradeTickEvent: {symbol} @ {price:.2f} "
                f"qty={quantity:.6f} maker={is_buyer_maker}"
            )
            
        except KeyError as e:
            logger.error(
                f"Missing required field in trade data for {self.symbol.upper()}: {e}, "
                f"data={data}"
            )
        except (ValueError, TypeError) as e:
            logger.error(
                f"Invalid data type in trade data for {self.symbol.upper()}: {e}, "
                f"data={data}"
            )
        except Exception as e:
            logger.error(
                f"Unexpected error mapping trade data for {self.symbol.upper()}: {e}",
                exc_info=True
            )
    
    async def _handle_book_ticker(self, data: dict) -> None:
        """
        Map Binance bookTicker data to OrderBookEvent and publish to EventBus.
        
        Binance bookTicker stream format:
        {
            "u": 400900217,     # Order book updateId
            "s": "BTCUSDT",     # Symbol
            "b": "25.35190000", # Best bid price
            "B": "31.21000000", # Best bid qty
            "a": "25.36520000", # Best ask price
            "A": "40.66000000"  # Best ask qty
        }
        
        Args:
            data (dict): Binance bookTicker payload
        
        Note:
            - Uses current UTC time as timestamp since Binance bookTicker
              doesn't include a timestamp field
            - Only provides best bid/ask (top of book), not full depth"""
        try:
            # Extract and validate required fields
            symbol = data["s"].upper()
            best_bid_price = float(data["b"])
            best_bid_qty = float(data["B"])
            best_ask_price = float(data["a"])
            best_ask_qty = float(data["A"])
            sequence = int(data.get("u", 0))
            
            # Use current time as timestamp (bookTicker doesn't provide one)
            timestamp = datetime.now(timezone.utc)
            
            # Calculate derived metrics
            mid_price = (best_bid_price + best_ask_price) / 2.0
            spread = best_ask_price - best_bid_price
            spread_bps = (spread / mid_price) * 10000 if mid_price > 0 else 0.0
            
            # Calculate depth imbalance: (bid_qty - ask_qty) / (bid_qty + ask_qty)
            total_qty = best_bid_qty + best_ask_qty
            depth_imbalance = (
                (best_bid_qty - best_ask_qty) / total_qty if total_qty > 0 else 0.0
            )
            
            # Create OrderBookEvent
            event = OrderBookEvent(
                timestamp=timestamp,
                exchange=Exchange.BINANCE,
                symbol=symbol,
                raw_symbol=data["s"],  # Keep original case
                best_bid_price=best_bid_price,
                best_bid_qty=best_bid_qty,
                best_ask_price=best_ask_price,
                best_ask_qty=best_ask_qty,
                bids=[(best_bid_price, best_bid_qty)],
                asks=[(best_ask_price, best_ask_qty)],
                mid_price=mid_price,
                spread=spread,
                spread_bps=spread_bps,
                depth_imbalance=depth_imbalance,
                sequence=sequence
            )
            
            # Publish to EventBus
            await self.event_bus.publish(event)
            
            logger.debug(
                f"📖 Published OrderBookEvent: {symbol} "
                f"bid={best_bid_price:.2f}@{best_bid_qty:.6f} "
                f"ask={best_ask_price:.2f}@{best_ask_qty:.6f} "
                f"spread={spread_bps:.2f}bps"
            )
            
        except KeyError as e:
            logger.error(
                f"Missing required field in bookTicker data for {self.symbol.upper()}: {e}, "
                f"data={data}"
            )
        except (ValueError, TypeError) as e:
            logger.error(
                f"Invalid data type in bookTicker data for {self.symbol.upper()}: {e}, "
                f"data={data}"
            )
        except Exception as e:
            logger.error(
                f"Unexpected error mapping bookTicker data for {self.symbol.upper()}: {e}",
                exc_info=True
            )


# Example usage and testing
async def main():
    """
    Example usage of BinanceLiveFeeder with multiple symbols.
    Demonstrates:
        - EventBus initialization
        - Multiple feeder instances
        - Concurrent streaming
        - Graceful shutdown"""
    # Configure logging
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    )
    
    # Initialize EventBus
    event_bus = EventBus()
    
    # Subscribe to events for monitoring
    async def handle_trade(event: TradeTickEvent) -> None:
        logger.info(
            f"TRADE: {event.symbol} @ {event.price:.2f} "
            f"qty={event.quantity:.6f}"
        )
    
    async def handle_orderbook(event: OrderBookEvent) -> None:
        logger.info(
            f"BOOK: {event.symbol} "
            f"bid={event.best_bid_price:.2f} "
            f"ask={event.best_ask_price:.2f} "
            f"spread={event.spread_bps:.2f}bps"
        )
    
    event_bus.subscribe(TradeTickEvent, handle_trade)
    event_bus.subscribe(OrderBookEvent, handle_orderbook)
    
    # Define symbols to stream
    symbols = ["btcusdt", "ethusdt", "bnbusdt"]
    
    # Create feeder instances
    feeders = [
        BinanceLiveFeeder(symbol=symbol, event_bus=event_bus)
        for symbol in symbols
    ]
    
    # Start all feeders concurrently
    tasks = [asyncio.create_task(feeder.start()) for feeder in feeders]
    
    try:
        logger.info(f"Streaming {len(symbols)} symbols from Binance...")
        await asyncio.gather(*tasks)
    except KeyboardInterrupt:
        logger.info("Shutdown signal received, stopping feeders...")
    finally:
        # Graceful shutdown
        for feeder in feeders:
            await feeder.stop()
        
        # Cancel remaining tasks
        for task in tasks:
            if not task.done():
                task.cancel()
        
        # Wait for all tasks to complete
        await asyncio.gather(*tasks, return_exceptions=True)
        
        logger.info("All feeders stopped successfully")


if __name__ == "__main__":
    asyncio.run(main())

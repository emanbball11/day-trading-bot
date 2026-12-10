"""Minimal Alpaca REST client (trading + market data) using requests.

Keys come from APCA_API_KEY_ID / APCA_API_SECRET_KEY. In a Claude cloud
environment the keys can instead be stored as network secrets, in which case
the proxy adds the headers and these variables stay empty.
"""
from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

import requests

PAPER_URL = "https://paper-api.alpaca.markets"
LIVE_URL = "https://api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"


class AlpacaError(RuntimeError):
    pass


class Alpaca:
    def __init__(self, mode: str = "paper", feed: str = "sip", session: requests.Session | None = None,
                 intraday_feed: str = "sip", intraday_delay_minutes: int = 16, live_feed: str = "iex"):
        if mode not in ("paper", "live", "halt"):
            raise ValueError(mode)
        # halt still talks to the paper endpoint unless explicitly live
        self.trade_url = LIVE_URL if mode == "live" and os.environ.get("BOT_ALLOW_LIVE") == "yes" else PAPER_URL
        if mode == "live" and self.trade_url != LIVE_URL:
            raise AlpacaError("mode is live but BOT_ALLOW_LIVE=yes is not set; refusing to guess")
        self.feed = feed
        self.intraday_feed, self.intraday_delay, self.live_feed = intraday_feed, intraday_delay_minutes, live_feed
        self.s = session or requests.Session()
        key, secret = os.environ.get("APCA_API_KEY_ID"), os.environ.get("APCA_API_SECRET_KEY")
        if key and secret:
            self.s.headers.update({"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret})

    # ---- low level -------------------------------------------------------
    def _req(self, method: str, url: str, **kw):
        for attempt in range(4):
            r = self.s.request(method, url, timeout=30, **kw)
            if r.status_code == 429:
                time.sleep(2 ** attempt)
                continue
            if r.status_code >= 400:
                raise AlpacaError(f"{method} {url} -> {r.status_code}: {r.text[:300]}")
            return r.json() if r.content else None
        raise AlpacaError(f"{method} {url} rate limited")

    def _t(self, method, path, **kw):
        return self._req(method, self.trade_url + path, **kw)

    def _d(self, path, **kw):
        return self._req("GET", DATA_URL + path, **kw)

    # ---- trading ---------------------------------------------------------
    def account(self) -> dict:
        return self._t("GET", "/v2/account")

    def clock(self) -> dict:
        return self._t("GET", "/v2/clock")

    def positions(self) -> list[dict]:
        return self._t("GET", "/v2/positions")

    def orders(self, status="open", after: str | None = None, symbols: str | None = None, nested=True) -> list[dict]:
        params = {"status": status, "limit": 500, "nested": str(nested).lower(), "direction": "desc"}
        if after:
            params["after"] = after
        if symbols:
            params["symbols"] = symbols
        return self._t("GET", "/v2/orders", params=params)

    def submit_bracket(self, symbol, qty, limit_price, take_profit, stop_price, client_order_id) -> dict:
        # gtc so the stop and take-profit keep protecting swing positions overnight. The monitor
        # cancels unfilled entries after entry_order_ttl_minutes.
        body = {
            "symbol": symbol, "qty": str(int(qty)), "side": "buy", "type": "limit",
            "time_in_force": "gtc", "limit_price": f"{limit_price:.2f}",
            "order_class": "bracket",
            "take_profit": {"limit_price": f"{take_profit:.2f}"},
            "stop_loss": {"stop_price": f"{stop_price:.2f}"},
            "client_order_id": client_order_id,
        }
        return self._t("POST", "/v2/orders", json=body)

    def submit_order(self, symbol, qty, side, type_, client_order_id, limit_price=None, stop_price=None,
                     time_in_force="day") -> dict:
        """A single order. Used for fractional trades, which Alpaca only takes as day orders, no brackets."""
        body = {"symbol": symbol, "qty": f"{qty:g}", "side": side, "type": type_,
                "time_in_force": time_in_force, "client_order_id": client_order_id}
        if limit_price is not None:
            body["limit_price"] = f"{limit_price:.2f}"
        if stop_price is not None:
            body["stop_price"] = f"{stop_price:.2f}"
        return self._t("POST", "/v2/orders", json=body)

    def fractionable(self) -> set[str]:
        """Symbols Alpaca allows fractional orders on."""
        assets = self._t("GET", "/v2/assets", params={"status": "active", "asset_class": "us_equity"})
        return {a["symbol"] for a in assets if a.get("fractionable") and a.get("tradable")}

    def order_by_client_id(self, client_order_id: str) -> dict | None:
        try:
            return self._t("GET", "/v2/orders:by_client_order_id",
                           params={"client_order_id": client_order_id, "nested": "true"})
        except AlpacaError as e:
            if "404" in str(e):
                return None
            raise

    def replace_stop(self, order_id: str, stop_price: float) -> dict:
        return self._t("PATCH", f"/v2/orders/{order_id}", json={"stop_price": f"{stop_price:.2f}"})

    def cancel_order(self, order_id: str):
        return self._t("DELETE", f"/v2/orders/{order_id}")

    def close_position(self, symbol: str):
        return self._t("DELETE", f"/v2/positions/{symbol}")

    def flatten(self, symbol: str, wait_s: float = 8.0):
        """Cancel every open order on a symbol (bracket legs hold the shares), then sell at market."""
        for o in self.orders("open", symbols=symbol, nested=False):
            try:
                self.cancel_order(o["id"])
            except AlpacaError:
                pass
        deadline = time.time() + wait_s
        while time.time() < deadline and self.orders("open", symbols=symbol, nested=False):
            time.sleep(0.5)
        return self.close_position(symbol)

    def portfolio_history(self, period="1A", timeframe="1D") -> dict:
        return self._t("GET", "/v2/account/portfolio/history", params={"period": period, "timeframe": timeframe})

    def asset(self, symbol: str) -> dict:
        return self._t("GET", f"/v2/assets/{symbol}")

    # ---- market data -----------------------------------------------------
    def daily_bars(self, symbols: list[str], days: int = 300) -> dict[str, list[dict]]:
        """Daily bars per symbol, oldest first. End is 16 minutes ago so the free plan can use SIP."""
        end = datetime.now(timezone.utc) - timedelta(minutes=16)
        start = end - timedelta(days=days)
        out: dict[str, list[dict]] = {}
        for i in range(0, len(symbols), 100):
            chunk = symbols[i:i + 100]
            params = {"symbols": ",".join(chunk), "timeframe": "1Day", "start": start.isoformat(),
                      "end": end.isoformat(), "adjustment": "all", "feed": self.feed, "limit": 10000}
            while True:
                data = self._d("/v2/stocks/bars", params=params)
                for sym, bars in (data.get("bars") or {}).items():
                    out.setdefault(sym, []).extend(bars)
                token = data.get("next_page_token")
                if not token:
                    break
                params["page_token"] = token
        return out

    def bars(self, symbols: list[str], timeframe: str, start: datetime, end: datetime | None = None,
             feed: str | None = None) -> dict[str, list[dict]]:
        """Bars of any timeframe, oldest first, split into chunks of 100 symbols."""
        end = end or datetime.now(timezone.utc)
        out: dict[str, list[dict]] = {}
        for i in range(0, len(symbols), 100):
            params = {"symbols": ",".join(symbols[i:i + 100]), "timeframe": timeframe,
                      "start": start.isoformat(), "end": end.isoformat(), "adjustment": "raw",
                      "feed": feed or self.feed, "limit": 10000}
            while True:
                data = self._d("/v2/stocks/bars", params=params)
                for sym, bars in (data.get("bars") or {}).items():
                    out.setdefault(sym, []).extend(bars)
                token = data.get("next_page_token")
                if not token:
                    break
                params["page_token"] = token
        return out

    def intraday_bars(self, symbols: list[str], start: datetime) -> dict[str, list[dict]]:
        """5-minute bars up to the newest the data plan allows."""
        end = datetime.now(timezone.utc) - timedelta(minutes=self.intraday_delay)
        return self.bars(symbols, "5Min", start, end, self.intraday_feed)

    def snapshots(self, symbols: list[str]) -> dict[str, dict]:
        """Latest trade, quote, today's and yesterday's daily bar (real-time feed)."""
        out: dict[str, dict] = {}
        for i in range(0, len(symbols), 200):
            data = self._d("/v2/stocks/snapshots", params={"symbols": ",".join(symbols[i:i + 200]),
                                                            "feed": self.live_feed})
            out.update({k: v for k, v in (data or {}).items() if v})
        return out

    def latest_trade(self, symbol: str) -> float:
        data = self._d(f"/v2/stocks/{symbol}/trades/latest", params={"feed": self.live_feed})
        return float(data["trade"]["p"])

    def latest_quote(self, symbol: str) -> dict:
        data = self._d(f"/v2/stocks/{symbol}/quotes/latest", params={"feed": self.live_feed})
        return data["quote"]

    def typical_spread_pct(self, symbol: str, n: int = 100) -> float | None:
        """Median bid-ask spread (% of mid) over the latest n all-exchange (SIP) quotes the plan allows.

        The free plan's real-time quote is IEX's own book, which is often far wider than the market's
        best bid and offer, so it is a poor spread check. Recent SIP quotes (delayed ~15 minutes on the
        free plan) show how tight the stock normally trades.
        """
        end = datetime.now(timezone.utc) - timedelta(minutes=self.intraday_delay)
        data = self._d(f"/v2/stocks/{symbol}/quotes", params={"feed": self.intraday_feed, "end": end.isoformat(),
                                                              "start": (end - timedelta(hours=1)).isoformat(),
                                                              "limit": n, "sort": "desc"})
        spreads = sorted(x for x in (spread_pct(q) for q in data.get("quotes") or []) if x is not None)
        if not spreads:
            return None
        return round(spreads[len(spreads) // 2], 3)

    def news(self, symbols: list[str] | None, days: float = 3, limit: int = 50, start: datetime | None = None) -> list[dict]:
        """Headlines, newest first. symbols=None means the whole market feed."""
        start = start or datetime.now(timezone.utc) - timedelta(days=days)
        params = {"start": start.isoformat(), "limit": min(limit, 50), "sort": "desc"}
        if symbols:
            params["symbols"] = ",".join(symbols)
        out: list[dict] = []
        while True:
            data = self._d("/v1beta1/news", params=params)
            out.extend(data.get("news", []))
            token = data.get("next_page_token")
            if not token or len(out) >= limit:
                return out[:limit]
            params["page_token"] = token


def spread_pct(quote: dict) -> float | None:
    """Bid-ask spread as % of the midpoint; None when the quote is one-sided."""
    bid, ask = float(quote.get("bp") or 0), float(quote.get("ap") or 0)
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    return 100 * (ask - bid) / ((ask + bid) / 2)

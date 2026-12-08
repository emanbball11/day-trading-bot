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
    def __init__(self, mode: str = "paper", feed: str = "sip", session: requests.Session | None = None):
        if mode not in ("paper", "live", "halt"):
            raise ValueError(mode)
        # halt still talks to the paper endpoint unless explicitly live
        self.trade_url = LIVE_URL if mode == "live" and os.environ.get("BOT_ALLOW_LIVE") == "yes" else PAPER_URL
        if mode == "live" and self.trade_url != LIVE_URL:
            raise AlpacaError("mode is live but BOT_ALLOW_LIVE=yes is not set; refusing to guess")
        self.feed = feed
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
        body = {
            "symbol": symbol, "qty": str(int(qty)), "side": "buy", "type": "limit",
            "time_in_force": "gtc", "limit_price": f"{limit_price:.2f}",
            "order_class": "bracket",
            "take_profit": {"limit_price": f"{take_profit:.2f}"},
            "stop_loss": {"stop_price": f"{stop_price:.2f}"},
            "client_order_id": client_order_id,
        }
        return self._t("POST", "/v2/orders", json=body)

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

    def latest_trade(self, symbol: str) -> float:
        data = self._d(f"/v2/stocks/{symbol}/trades/latest", params={"feed": "iex"})
        return float(data["trade"]["p"])

    def news(self, symbols: list[str], days: int = 14, limit: int = 20) -> list[dict]:
        start = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        data = self._d("/v1beta1/news", params={"symbols": ",".join(symbols), "start": start,
                                                 "limit": limit, "sort": "desc"})
        return data.get("news", [])

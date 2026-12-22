#!/usr/bin/env python3
"""Live race bot for the Archipelago Steady Momentum Desk.

Runs unattended for the full 24-hour predicted.gg paper race
(2026-12-22T12:00Z to 2026-12-23T12:00Z) and trades a small,
trend-sized BTC/ETH/SOL spot basket.  Design constraints, in the
order the scorer enforces them:

1. Validity first.  Every order carries ``client_order_id`` of the
   form ``mf1.<commit8>.<n>`` with a monotone counter persisted to
   disk *before* the order is sent, so a crash or restart can never
   reuse a tag or place an untagged order.  Only crypto spot
   symbols are ever touched.  The staged entry (three slices per
   asset) clears the 10-fill gate within minutes of each split
   instead of hoping rebalances accumulate in time.
2. Two steady splits beat one hero split.  MPPM at gamma = 10
   turns a +0.2% / -0.2% pair into a below-cash score, so the bot
   locks a split once it is comfortably green (flatten and sit in
   cash), flattens into every split boundary, and cuts the book
   on a drawdown guard instead of riding a loser through midnight
   UTC hoping for a rebound.
3. Small tranches, always awake.  No single order exceeds 4.5% of
   equity; the loop ticks every minute, survives API errors, and
   writes a heartbeat line per tick so a watchdog (or a human) can
   tell a quiet market from a dead process.

Credentials come from the environment (``PREDICTED_API_KEY``) and
are never written to the repository or the log.  Market data for
the signal comes from Coinbase Exchange public candles/tickers;
execution and accounting are predicted.gg's own API.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from signals import (  # noqa: E402
    MAX_TRANCHE_WEIGHT,
    MIN_TRADE_WEIGHT,
    mppm_gamma10,
    read_trend,
    target_weights,
)

API_BASE = os.environ.get("PREDICTED_API_BASE", "https://api.predicted.gg")
COINBASE_BASE = "https://api.exchange.coinbase.com"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "Chrome/131.0 Safari/537.36 ArchipelagoSteadyMomentumDesk/1.0"
)
SYMBOLS = ["BTC-USD", "ETH-USD", "SOL-USD"]
RACE_START = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
RACE_END = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
TICK_SECONDS = 60

# Split-management thresholds (fractions of split-open equity).
PROFIT_LOCK_EARLY = 0.0015   # lock a split at +0.15% with >3h left
PROFIT_LOCK_LATE = 0.0008    # lock at +0.08% inside the last 3h
DRAWDOWN_GUARD = 0.0035      # flatten if equity falls 0.35% off peak
SPLIT_LOSS_GUARD = -0.0030   # flatten if the split is down 0.30%
FLATTEN_BEFORE_END_MIN = 12  # crystallise before each split boundary
COOLDOWN_MINUTES = 45        # pause after a guard flatten


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def log(message: str) -> None:
    stamp = utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"{stamp} {message}", flush=True)


class HttpError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:200]}")
        self.status = status
        self.body = body


def http_json(method: str, url: str, api_key: str | None = None,
              payload: dict | None = None, timeout: int = 30) -> dict:
    """One JSON HTTP call with the headers both venues expect."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    last_error: Exception | None = None
    for attempt in range(3):
        request = urllib.request.Request(
            url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode())
        except urllib.error.HTTPError as err:
            raise HttpError(err.code, err.read().decode(errors="replace")) from err
        except (urllib.error.URLError, ConnectionError, TimeoutError) as err:
            # A dropped connection on an idempotent read (or on an
            # order carrying an idempotency key) is safe to retry.
            last_error = err
            time.sleep(1.5 * (attempt + 1))
    raise ConnectionError(f"{method} {url} failed after retries: {last_error}")


class Desk:
    """Stateful race desk: account view, tags, splits, orders."""

    def __init__(self, api_key: str, commit8: str, state_path: str,
                 dry_run: bool = False):
        self.api_key = api_key
        self.commit8 = commit8
        self.state_path = state_path
        self.dry_run = dry_run
        self.state = self._load_state()
        self._candle_cache: dict[str, tuple[float, list[float]]] = {}

    # -- persistent state -------------------------------------------------
    def _load_state(self) -> dict:
        try:
            with open(self.state_path) as handle:
                state = json.load(handle)
        except (OSError, ValueError):
            state = {}
        state.setdefault("counter", 0)
        state.setdefault("splits", {})       # day -> {open, peak, locked, size_factor}
        state.setdefault("cooldown_until", None)
        state.setdefault("entry_stage", 0)   # staged-entry slice index
        state.setdefault("orders_sent", 0)
        return state

    def _save_state(self) -> None:
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as handle:
            json.dump(self.state, handle, indent=1, sort_keys=True)
        os.replace(tmp, self.state_path)

    def next_tag(self) -> str:
        """Allocate the next mf1 tag and persist it before use."""
        self.state["counter"] += 1
        self._save_state()
        return f"mf1.{self.commit8}.{self.state['counter']}"

    # -- venue reads --------------------------------------------------------
    def account(self) -> dict:
        return http_json("GET", f"{API_BASE}/v1/account", self.api_key)

    def positions(self) -> dict[str, dict]:
        raw = http_json("GET", f"{API_BASE}/v1/positions", self.api_key)
        items = raw.get("items", []) if isinstance(raw, dict) else raw
        return {p["symbol"]: p for p in items if float(p.get("qty", 0)) != 0}

    def fills_count(self) -> int:
        raw = http_json("GET", f"{API_BASE}/v1/fills?limit=200", self.api_key)
        items = raw.get("items", []) if isinstance(raw, dict) else raw
        return len(items)

    # -- market data (signal only) -----------------------------------------
    def closes(self, symbol: str) -> list[float]:
        """5-minute closes, oldest first, cached for four minutes."""
        cached = self._candle_cache.get(symbol)
        if cached and time.time() - cached[0] < 240:
            return cached[1]
        url = f"{COINBASE_BASE}/products/{symbol}/candles?granularity=300"
        rows = http_json("GET", url)
        # Coinbase rows: [time, low, high, open, close, volume], newest first.
        closes = [float(row[4]) for row in reversed(rows)]
        self._candle_cache[symbol] = (time.time(), closes)
        return closes

    def spot(self, symbol: str, fallback: float) -> float:
        try:
            ticker = http_json("GET", f"{COINBASE_BASE}/products/{symbol}/ticker")
            return float(ticker["price"])
        except Exception:
            return fallback

    # -- orders --------------------------------------------------------------
    def place_market(self, symbol: str, side: str, qty: float,
                     qty_text: str | None = None) -> dict | None:
        """Send one tagged market order; log the venue's answer."""
        tag = self.next_tag()
        qty_str = qty_text if qty_text is not None else format_qty(qty)
        payload = {
            "client_order_id": tag,
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "qty": qty_str,
            "type": "market",
            "time_in_force": "gtc",
        }
        if self.dry_run:
            log(f"DRY-RUN would send {tag} {side} {qty_str} {symbol}")
            return None
        answer = http_json("POST", f"{API_BASE}/v1/orders", self.api_key, payload)
        self.state["orders_sent"] += 1
        self._save_state()
        order = answer.get("order", {})
        log(
            f"ORDER {tag} {side} {qty_str} {symbol} -> "
            f"status={order.get('status')} filled={order.get('filled_qty')} "
            f"avg={order.get('avg_fill_price')} fees={order.get('fees')}"
        )
        return answer

    def flatten(self, positions: dict[str, dict], reason: str) -> None:
        """Sell every open position in full, exact venue quantities."""
        for symbol, pos in sorted(positions.items()):
            qty_text = str(pos["qty"])
            log(f"FLATTEN {symbol} qty={qty_text} reason={reason}")
            try:
                self.place_market(symbol, "sell", float(qty_text), qty_text)
            except Exception as err:  # keep flattening the rest
                log(f"FLATTEN-ERROR {symbol}: {err}")
        self.state["entry_stage"] = 0
        self._save_state()

    # -- split bookkeeping ---------------------------------------------------
    def split_state(self, now: datetime, equity: float) -> tuple[str, dict]:
        day = now.strftime("%Y-%m-%d")
        splits = self.state["splits"]
        if day not in splits:
            splits[day] = {
                "open_equity": equity,
                "peak_equity": equity,
                "locked": False,
                "size_factor": 1.0,
            }
            self.state["entry_stage"] = 0
            self._save_state()
            log(f"SPLIT-OPEN day={day} open_equity={equity:.2f}")
        split = splits[day]
        if equity > split["peak_equity"]:
            split["peak_equity"] = equity
            self._save_state()
        return day, split

    def split_end(self, now: datetime) -> datetime:
        """Next UTC midnight, capped at the race end."""
        midnight = (now + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0)
        return min(midnight, RACE_END)

    # -- one decision tick -----------------------------------------------------
    def tick(self) -> None:
        now = utcnow()
        account = self.account()
        equity = float(account["equity"])
        positions = self.positions()
        day, split = self.split_state(now, equity)
        split_open = float(split["open_equity"])
        split_return = equity / split_open - 1.0
        minutes_left = (self.split_end(now) - now).total_seconds() / 60.0

        readings = {}
        prices = {}
        for symbol in SYMBOLS:
            closes = self.closes(symbol)
            readings[symbol] = read_trend(symbol, closes)
            prices[symbol] = self.spot(symbol, readings[symbol].last)
        weights_now = {}
        for symbol in SYMBOLS:
            pos = positions.get(symbol)
            if pos is None:
                weights_now[symbol] = 0.0
            elif pos.get("market_value") is not None:
                weights_now[symbol] = float(pos["market_value"]) / equity
            else:
                weights_now[symbol] = float(pos["qty"]) * prices[symbol] / equity

        log(
            f"TICK equity={equity:.2f} split={day} split_ret={split_return:+.4%} "
            f"mins_left={minutes_left:.0f} locked={split['locked']} "
            f"stage={self.state['entry_stage']} "
            f"orders_sent={self.state['orders_sent']} "
            + " ".join(
                f"{s.split('-')[0]}:score={readings[s].score:+.2f},w={weights_now[s]:.3f}"
                for s in SYMBOLS
            )
        )

        if now >= RACE_END:
            log("RACE-ENDED no further orders")
            return

        # 1) Crystallise into the split boundary / race end.
        if minutes_left <= FLATTEN_BEFORE_END_MIN and positions:
            self.flatten(positions, "split-boundary")
            split["locked"] = True
            self._save_state()
            return

        # 2) Profit lock: a banked green split is worth more under
        #    gamma=10 than the extra drift of staying exposed.
        lock_at = PROFIT_LOCK_EARLY if minutes_left > 180 else PROFIT_LOCK_LATE
        if not split["locked"] and split_return >= lock_at and positions:
            self.flatten(positions, f"profit-lock ret={split_return:+.4%}")
            split["locked"] = True
            self._save_state()
            log(f"LOCKED split={day} ret={split_return:+.4%} "
                f"mppm_if_flat={mppm_gamma10([split_return]):.3f}")
            return
        if split["locked"]:
            return

        # 3) Drawdown / split-loss guards.
        peak = float(split["peak_equity"])
        if positions and (equity <= peak * (1.0 - DRAWDOWN_GUARD)
                          or split_return <= SPLIT_LOSS_GUARD):
            self.flatten(positions, f"guard ret={split_return:+.4%} peak={peak:.2f}")
            split["size_factor"] = 0.5
            self.state["cooldown_until"] = (
                now + timedelta(minutes=COOLDOWN_MINUTES)).isoformat()
            self._save_state()
            return
        cooldown = self.state.get("cooldown_until")
        if cooldown and now < datetime.fromisoformat(cooldown):
            log(f"COOLDOWN until {cooldown}")
            return

        # 4) Trend-sized target book, entered in three slices so the
        #    fill gate clears early and no single print is the book.
        targets = target_weights(readings)
        ramp = [0.40, 0.72, 1.0][min(self.state["entry_stage"], 2)]
        size_factor = float(split.get("size_factor", 1.0))
        traded = False
        for symbol in SYMBOLS:
            target = targets[symbol] * ramp * size_factor
            current = weights_now[symbol]
            diff = target - current
            if targets[symbol] == 0.0 and current > 0.002:
                diff = -current  # trend broke: leave in full
            elif abs(diff) < MIN_TRADE_WEIGHT:
                continue
            tranche = max(-MAX_TRANCHE_WEIGHT, min(MAX_TRANCHE_WEIGHT, diff))
            notional = tranche * equity
            price = prices[symbol]
            if price <= 0:
                continue
            if tranche > 0:
                self.place_market(symbol, "buy", notional / price)
            else:
                held = float(positions[symbol]["qty"])
                qty = min(held, abs(notional) / price)
                qty_text = str(positions[symbol]["qty"]) if qty >= held else None
                self.place_market(symbol, "sell", qty, qty_text)
            traded = True
        if traded and self.state["entry_stage"] < 2:
            self.state["entry_stage"] += 1
            self._save_state()


def format_qty(qty: float) -> str:
    """Decimal-string quantity, 8dp, no trailing zeros, never sci notation."""
    text = f"{qty:.8f}".rstrip("0").rstrip(".")
    return text if text else "0"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit8", default=os.environ.get("COMMIT8", ""))
    parser.add_argument("--state", default=os.path.expanduser(
        "~/.config/predicted-race-01-state.json"))
    parser.add_argument("--once", action="store_true", help="one tick, then exit")
    parser.add_argument("--dry-run", action="store_true",
                        help="decide and log, but send no orders")
    args = parser.parse_args(argv)

    api_key = os.environ.get("PREDICTED_API_KEY", "")
    if not api_key:
        log("FATAL PREDICTED_API_KEY is not set")
        return 2
    if len(args.commit8) != 8:
        log("FATAL --commit8 / $COMMIT8 must be the 8-char submitted commit prefix")
        return 2

    desk = Desk(api_key, args.commit8, args.state, dry_run=args.dry_run)
    log(f"START commit8={args.commit8} dry_run={args.dry_run} "
        f"counter={desk.state['counter']} race {RACE_START}..{RACE_END}")
    while True:
        try:
            desk.tick()
        except HttpError as err:
            log(f"HTTP-ERROR {err}")
            if err.status == 429:
                time.sleep(30)
        except Exception as err:  # the desk must not die on one bad tick
            log(f"TICK-ERROR {type(err).__name__}: {err}")
        if args.once:
            return 0
        if utcnow() > RACE_END + timedelta(minutes=30):
            log("STOP race window long past; exiting")
            return 0
        time.sleep(TICK_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

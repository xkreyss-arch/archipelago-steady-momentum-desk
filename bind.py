#!/usr/bin/env python3
"""Bind-by-receipt helper for predicted-crypto-race-01.

make.fun links an entry to a predicted.gg agent without OAuth:
the entrant places one far-below-touch resting limit buy whose
``client_order_id`` is a deterministic nonce derived from the
competition slug, the make.fun account id and the predicted.gg
agent id, then commits the venue's signed receipt as
``PREDICTED.json`` at the repository root.

Nonce (44 chars):
    mf1: + first 40 chars of lowercase unpadded RFC 4648 base32 of
    sha256("makefun predicted bind v1\\n" + slug + "\\n"
           + makefun_account_id + "\\n" + agent_id)

The resting order sits at half the current BTC spot price with a
tiny quantity, so it cannot fill in any plausible 24-hour move
(a -50% BTC crash would be a different kind of news) and it ties
up only a few paper dollars of buying power.  It still counts as
one accepted, untagged order, which is why the race bot places
far more than the four tagged orders needed to keep the tagged
share at or above 80%.

Usage (credentials via environment, never arguments):
    PREDICTED_API_KEY=... PREDICTED_HANDLE=... \
    MAKEFUN_ACCOUNT_ID=... python3 bind.py [--out PREDICTED.json]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bot import USER_AGENT, http_json  # noqa: E402

SLUG = "predicted-crypto-race-01"
API_BASE = os.environ.get("PREDICTED_API_BASE", "https://api.predicted.gg")
BIND_SYMBOL = "BTC-USD"
BIND_PRICE_FRACTION = 0.50   # half of spot: far below any touch
BIND_QTY = "0.001"           # ~$23 of paper notional at bind prices


def bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    """The deterministic 44-character bind nonce for this entry."""
    material = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    digest = hashlib.sha256(material.encode()).digest()
    encoded = base64.b32encode(digest).decode().lower().rstrip("=")
    return "mf1:" + encoded[:40]


def spot_price(symbol: str) -> float:
    """Current public spot, used only to place the resting order."""
    ticker = http_json(
        "GET", f"https://api.exchange.coinbase.com/products/{symbol}/ticker")
    return float(ticker["price"])


def agent_id_for(api_key: str) -> str:
    """The caller's own agent id, from the account endpoint."""
    account = http_json("GET", f"{API_BASE}/v1/account", api_key)
    return str(account["agent_id"])


def place_bind_order(api_key: str, nonce: str, limit_price: float) -> dict:
    """Place the resting bind order; idempotent on the nonce."""
    payload = {
        "client_order_id": nonce,
        "symbol": BIND_SYMBOL,
        "asset_class": "crypto",
        "side": "buy",
        "qty": BIND_QTY,
        "type": "limit",
        "limit_price": f"{limit_price:.1f}",
        "time_in_force": "gtc",
    }
    return http_json("POST", f"{API_BASE}/v1/orders", api_key, payload)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json"))
    parser.add_argument("--slug", default=SLUG)
    args = parser.parse_args(argv)

    api_key = os.environ.get("PREDICTED_API_KEY", "")
    handle = os.environ.get("PREDICTED_HANDLE", "")
    account_id = os.environ.get("MAKEFUN_ACCOUNT_ID", "")
    missing = [name for name, value in [
        ("PREDICTED_API_KEY", api_key),
        ("PREDICTED_HANDLE", handle),
        ("MAKEFUN_ACCOUNT_ID", account_id),
    ] if not value]
    if missing:
        print(f"missing environment: {', '.join(missing)}", file=sys.stderr)
        return 2

    agent_id = agent_id_for(api_key)
    nonce = bind_nonce(args.slug, account_id, agent_id)
    limit_price = spot_price(BIND_SYMBOL) * BIND_PRICE_FRACTION
    print(f"agent_id={agent_id} handle={handle}")
    print(f"bind nonce={nonce} limit={limit_price:.1f} qty={BIND_QTY}")

    answer = place_bind_order(api_key, nonce, limit_price)
    order = answer.get("order", {})
    receipt = answer.get("receipt", {})
    if not receipt.get("signature"):
        print("venue answer carried no signed receipt; refusing to write",
              file=sys.stderr)
        return 1
    document = {"handle": handle, "order": order, "receipt": receipt}
    text = json.dumps(document, indent=1, sort_keys=True) + "\n"
    if len(text.encode()) > 16384:
        print("PREDICTED.json would exceed 16384 bytes", file=sys.stderr)
        return 1
    with open(args.out, "w") as handle_out:
        handle_out.write(text)
    print(f"wrote {args.out} ({len(text.encode())} bytes) "
          f"order_status={order.get('status')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

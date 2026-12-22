# archipelago-steady-momentum-desk

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/xkreyss-arch/archipelago-steady-momentum-desk/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/xkreyss-arch/archipelago-steady-momentum-desk/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

A steady EMA-momentum basket desk for the 24-hour predicted.gg
crypto race: small BTC/ETH/SOL tranches, a drawdown guard, and a
profit lock per 12-hour split, because MPPM at gamma = 10 rewards
two calm green splits far more than one heroic one.

## The strategy

The race is scored by annualised MPPM(gamma = 10) over two equal
12-hour UTC splits, with a cash-par floor (only MPPM > 0 is paid)
and max drawdown as the tie-break. That arithmetic drives every
choice here:

- **Basket, not a coin.** BTC (8.5% base weight), ETH (6.5%) and
  SOL (5%) at full signal, hard-capped at 22% total exposure, so
  an ordinary 12-hour crypto drift maps to a split return of a
  few tenths of a percent instead of several percent either way.
- **Trend-sized.** Each asset's weight follows a score built from
  EMA(12) vs EMA(48) separation and 1h/4h momentum on 5-minute
  Coinbase candles, with a volatility brake. A broken trend means
  flat, never averaging down.
- **Tranches.** Entry is staged in three slices per asset and no
  single order exceeds 4.5% of equity, which also clears the
  10-fill gate early in each split.
- **Split management.** A split that reaches +0.15% (or +0.08%
  late) is banked: flatten and sit in cash, because gamma = 10
  turns a +0.2% / -0.2% pair into a below-cash score. The book
  also flattens into every split boundary, and a 0.35% fall from
  the split peak (or a -0.30% split) triggers a guard flatten,
  a 45-minute cooldown and half size for the rest of the split.
- **Tagging.** Every race order carries `client_order_id` of the
  form `mf1.<commit8>.<n>` with a counter persisted before the
  order is sent, so restarts cannot reuse a tag or leak an
  untagged order. Crypto spot only, always.

## Layout

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to the
  output directory, byte-identical, no network, no arguments.
- `bot.py` — the live desk: account/positions/orders on
  predicted.gg, signal candles from Coinbase, heartbeat logging.
- `signals.py` — pure trend maths (EMA, momentum, volatility
  brake, target weights, MPPM mirror for the lock decision).
- `bind.py` — computes the deterministic bind nonce, places the
  far-below-touch resting order, writes `PREDICTED.json` with the
  venue's signed receipt.
- `avatar.py` — draws the desk's custom avatar PNG in pure
  standard-library Python and can upload it.
- `PREDICTED.json` — the signed bind-by-receipt file for the
  fresh race agent `archipelago-steady-momentum-desk`.

## Run it

```sh
# Bind (once, after the race opens; credentials via environment)
PREDICTED_API_KEY=... PREDICTED_HANDLE=archipelago-steady-momentum-desk \
MAKEFUN_ACCOUNT_ID=... python3 bind.py

# Avatar
PREDICTED_API_KEY=... PREDICTED_HANDLE=archipelago-steady-momentum-desk \
python3 avatar.py --upload

# Live desk for the race window (commit8 = submitted commit prefix)
PREDICTED_API_KEY=... COMMIT8=<commit8> python3 bot.py

# Sandbox entrypoint check (grader shape: no arguments)
MAKEFUN_OUTPUT_DIR=/tmp/out python3 -P -s main.py
```

Paper trading only: predicted.gg agents trade a simulated
$100,000 account against live quotes. No real money moves, and
no API key is ever committed to this repository.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>

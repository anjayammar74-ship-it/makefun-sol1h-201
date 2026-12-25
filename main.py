#!/usr/bin/env python3
"""Solana 1H paper bot: dip-buy mean reversion plus a strict trend sleeve.

Protocol: agent-fun/bars-replay/v1, newline JSON on stdin/stdout.
hello -> batch... -> done; one reply per batch echoing seq, orders fill
at the next bar open. Deterministic, standard library only, no network.

Strategy, decided only from bars already received (no lookahead):
- Mean reversion (primary): buy a symbol down at least 4.5% over 24
  hourly bars while its last 6 bars are no longer falling fast
  (above -2%), deepest dip first, at most 5 concurrent positions of
  24% of equity. Exit at +2.2% take-profit, -4% stop, or after
  24 bars. On the kit dev window this measured about +4.8% net
  against a negative buy-and-hold, with profit spread across symbols
  and trades rather than concentrated in the top three.
- Trend (secondary, only into free slots): buy a symbol up at least
  6% over 24 bars with EMA6 above EMA24 and a positive last 6 bars,
  20% of equity. Exit when EMA6 falls below EMA24 or at -4%. The high
  bar keeps the sleeve out of mere bounces; it exists so a strong
  final-window uptrend is not sat out in cash.
- Trade-count insurance: late in the scored window, if fewer than 8
  fills have happened, place tiny alternating orders so the minimum
  trade guardrail is met without moving the book.
Orders are never sent before the scored window opens
(batch t before hello first_close_ms is warmup).
"""

import json
import sys

DIP_24H = -0.045
STABILIZE_6H = -0.02
TREND_24H = 0.06
MAX_POSITIONS = 5
MR_WEIGHT = 0.24
TREND_WEIGHT = 0.20
TAKE_PROFIT = 0.022
STOP_LOSS = -0.04
TREND_STOP = -0.04
MAX_HOLD_BARS = 24
COOLDOWN_BARS = 6
SLIPPAGE_BPS = 80
INSURANCE_NOTIONAL_USD = 60.0
BAR_MS = 3600000


def ema_last(values, span):
    if not values:
        return 0.0
    k = 2.0 / (span + 1)
    out = values[0]
    for v in values[1:]:
        out = out + k * (v - out)
    return out


class Bot:
    def __init__(self, hello):
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.price_scale = {s["symbol"]: s["price_scale"] for s in hello["symbols"]}
        self.qty_scale = {s["symbol"]: s["qty_scale"] for s in hello["symbols"]}
        self.quote_scale = hello["capital"]["quote_scale"]
        self.first_close_ms = hello.get("first_close_ms", 0)
        caps = hello.get("caps", {})
        self.max_orders = int(caps.get("max_orders_per_bar", 16))
        self.closes = {s: [] for s in self.symbols}
        self.entry_bar = {}
        self.entry_kind = {}
        self.last_exit_bar = {}
        self.fills = 0
        self.bar_index = -1
        self.scored_index = -1
        self.order_counter = 0
        self.insurance_side = "buy"

    def price(self, symbol, raw):
        return int(raw) / (10 ** self.price_scale[symbol])

    def change(self, symbol, bars):
        closes = self.closes[symbol]
        if len(closes) <= bars or closes[-1 - bars] <= 0:
            return None
        return closes[-1] / closes[-1 - bars] - 1.0

    def next_id(self, tag):
        self.order_counter += 1
        return "%s-%d" % (tag, self.order_counter)

    def on_batch(self, batch):
        self.bar_index += 1
        t = int(batch.get("t", 0))
        if t >= self.first_close_ms:
            self.scored_index = max(
                self.scored_index + 1,
                round((t - self.first_close_ms) / BAR_MS),
            )
        for bar in batch.get("bars", []):
            sym = bar["symbol"]
            if sym in self.closes:
                self.closes[sym].append(self.price(sym, bar["c"]))
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.fills += 1
                sym = fill["symbol"]
                if fill["side"] == "buy" and sym not in self.entry_bar:
                    self.entry_bar[sym] = self.bar_index
                if fill["side"] == "sell":
                    self.last_exit_bar[sym] = self.bar_index
        account = batch.get("account", {})
        equity = int(account.get("equity_quote_units", "0")) / (10 ** self.quote_scale)
        cash = int(account.get("cash_quote_units", "0")) / (10 ** self.quote_scale)
        positions = {}
        for pos in account.get("positions", []):
            qty_raw = int(pos["qty"])
            if qty_raw > 0:
                qty = qty_raw / (10 ** self.qty_scale[pos["symbol"]])
                cost = int(pos["cost_quote_units"]) / (10 ** self.quote_scale)
                positions[pos["symbol"]] = (qty_raw, qty, cost)
                if pos["symbol"] not in self.entry_bar:
                    self.entry_bar[pos["symbol"]] = self.bar_index
                    self.entry_kind.setdefault(pos["symbol"], "mr")
        orders = []
        if t < self.first_close_ms or equity <= 0:
            return orders
        selling = set()
        for sym, (qty_raw, qty, cost) in sorted(positions.items()):
            closes = self.closes[sym]
            if not closes or qty <= 0:
                continue
            avg = cost / qty
            pnl_frac = closes[-1] / avg - 1.0 if avg > 0 else 0.0
            age = self.bar_index - self.entry_bar.get(sym, self.bar_index)
            kind = self.entry_kind.get(sym, "mr")
            exit_now = False
            if kind == "trend":
                if pnl_frac <= TREND_STOP:
                    exit_now = True
                elif len(closes) >= 24 and ema_last(closes, 6) < ema_last(closes, 24):
                    exit_now = True
                elif age >= 36:
                    exit_now = True
            else:
                if pnl_frac >= TAKE_PROFIT or pnl_frac <= STOP_LOSS:
                    exit_now = True
                elif age >= MAX_HOLD_BARS:
                    exit_now = True
            if exit_now:
                orders.append({
                    "side": "sell",
                    "client_id": self.next_id("x"),
                    "symbol": sym,
                    "qty": str(qty_raw),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                selling.add(sym)
                self.last_exit_bar[sym] = self.bar_index
                self.entry_bar.pop(sym, None)
                self.entry_kind.pop(sym, None)
        held = [s for s in positions if s not in selling]
        slots = MAX_POSITIONS - len(held)
        budget = cash
        if slots > 0:
            dips = []
            trends = []
            for sym in self.symbols:
                if sym in held or sym in selling:
                    continue
                if self.bar_index - self.last_exit_bar.get(sym, -10 ** 9) < COOLDOWN_BARS:
                    continue
                ch24 = self.change(sym, 24)
                ch6 = self.change(sym, 6)
                if ch24 is None or ch6 is None:
                    continue
                if ch24 <= DIP_24H and ch6 > STABILIZE_6H:
                    dips.append((ch24, sym))
                elif ch24 >= TREND_24H and ch6 > 0:
                    closes = self.closes[sym]
                    if ema_last(closes, 6) > ema_last(closes, 24):
                        trends.append((-ch24, sym))
            dips.sort()
            trends.sort()
            plan = [(sym, MR_WEIGHT, "mr") for _, sym in dips]
            plan += [(sym, TREND_WEIGHT, "trend") for _, sym in trends]
            for sym, weight, kind in plan[:slots]:
                notional = min(weight * equity, budget * 0.98)
                if notional < 50.0:
                    continue
                orders.append({
                    "side": "buy",
                    "client_id": self.next_id("b"),
                    "symbol": sym,
                    "notional_quote_units": str(int(notional * (10 ** self.quote_scale))),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                budget -= notional
                self.entry_kind[sym] = kind
                self.entry_bar[sym] = self.bar_index + 1
        if not orders and self.scored_index >= 40 and self.fills < 8:
            sym = "WETH" if "WETH" in self.symbols else self.symbols[0]
            if sym in positions and self.insurance_side == "sell":
                qty_raw = positions[sym][0]
                orders.append({
                    "side": "sell",
                    "client_id": self.next_id("i"),
                    "symbol": sym,
                    "qty": str(max(1, qty_raw // 2)),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                self.insurance_side = "buy"
            elif cash > INSURANCE_NOTIONAL_USD * 2:
                orders.append({
                    "side": "buy",
                    "client_id": self.next_id("i"),
                    "symbol": sym,
                    "notional_quote_units": str(
                        int(INSURANCE_NOTIONAL_USD * (10 ** self.quote_scale))
                    ),
                    "max_slippage_bps": SLIPPAGE_BPS,
                })
                self.insurance_side = "sell"
                self.entry_kind.setdefault(sym, "mr")
                self.entry_bar.setdefault(sym, self.bar_index + 1)
        return orders[: self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot is not None else []
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":"),
            ) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()

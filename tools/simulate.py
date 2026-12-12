#!/usr/bin/env python3
"""Synthetic replay check for main.py.

Builds a fake six-hour tape of pump.fun-style curves in several regimes
(bounce after a crowd dip, fade to zero, sideways chop, straight rocket,
creator rug), feeds it to the bot batch by batch with a simplified
constant-product fill model (1.25% curve fee, tx fee per order, two-slot
latency), and reports net PnL, fills, distinct mints, max drawdown and
peak-to-final retention. Deterministic per seed.
"""

import math
import os
import random
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from main import Bot, LAMPORTS  # noqa: E402

SLOTS = 36000
FEE = 0.0125
TX_FEE = 105_000


class Curve:
    def __init__(self, rng, idx, kind, born):
        self.mint = "Mint%04d" % idx
        self.creator = "Creator%04d" % idx
        self.kind = kind
        self.born = born
        self.price = 3e-8
        self.rq = 0.2                      # real SOL reserve
        self.peak_price = self.price
        self.phase_t = 0
        self.users = ["u%d_%d" % (idx, i) for i in range(40)]
        self.rng = rng
        self.dead = False

    def drift(self, slot):
        """Per-slot log drift and trade intensity for this regime."""
        age = slot - self.born
        k = self.kind
        if k == "bounce":
            if age < 1500:
                return 0.0016, 0.10        # crowd pump
            if age < 2600:
                return -0.0009, 0.08       # dip
            if age < 5200:
                return 0.0011, 0.10        # crowd returns, second leg
            return -0.0006, 0.04
        if k == "fade":
            if age < 1500:
                return 0.0015, 0.10
            return -0.0011, 0.06
        if k == "chop":
            return 0.00035 if age < 1200 else 0.0, 0.05
        if k == "rocket":
            return (0.0022, 0.10) if age < 4000 else (-0.0008, 0.05)
        if k == "rug":
            if age < 1800:
                return 0.0017, 0.10
            return -0.004, 0.08
        return 0.0, 0.03


def run(seed, mix):
    rng = random.Random(seed)
    curves = []
    idx = 0
    for kind, count in mix:
        for _ in range(count):
            born = rng.randrange(0, SLOTS - 9000)
            curves.append(Curve(rng, idx, kind, born))
            idx += 1
    bot = Bot()
    bot.on_hello({"type": "hello",
                  "capital": {"lamports": str(10 * LAMPORTS)}})
    cash = 10 * LAMPORTS
    positions = {}          # mint -> [tokens, cost]
    pending = []            # (fill_slot, order)
    fills_next = []
    equity_curve = []
    fill_count = 0
    seq = 0
    by_mint = {c.mint: c for c in curves}

    for slot in range(SLOTS):
        # resolve pending orders (two-slot latency already applied)
        still = []
        for fill_slot, order in pending:
            if fill_slot > slot:
                still.append((fill_slot, order))
                continue
            c = by_mint[order["mint"]]
            fill = {"client_id": order["client_id"], "mint": c.mint,
                    "side": order["side"], "status": "filled",
                    "reason": None, "decided_slot": slot - 2, "slot": slot,
                    "quote_lamports": "0", "token_amount": "0",
                    "fee_lamports": "0", "tx_fee_lamports": str(TX_FEE),
                    "fee_fallback": False}
            if rng.random() < 0.02:
                fill["status"] = "failed"
                cash -= TX_FEE
            elif order["side"] == "buy":
                size = int(order["quote_lamports"])
                if size + TX_FEE > cash:
                    fill["status"] = "rejected"
                    fill["reason"] = "insufficient_cash"
                else:
                    impact = size / LAMPORTS / (c.rq + 30.0)
                    tokens = int(size * (1 - FEE) / c.price
                                 / (1 + impact))
                    cash -= size + TX_FEE
                    pos = positions.setdefault(c.mint, [0, 0])
                    pos[0] += tokens
                    pos[1] += size
                    fill["quote_lamports"] = str(size)
                    fill["token_amount"] = str(tokens)
                    fill_count += 1
            else:
                pos = positions.get(c.mint)
                want = int(order["token_amount"])
                if not pos or want > pos[0]:
                    fill["status"] = "rejected"
                    fill["reason"] = "insufficient_tokens"
                else:
                    gross = want * c.price
                    impact = gross / LAMPORTS / (c.rq + 30.0)
                    proceeds = int(gross * (1 - FEE) / (1 + impact))
                    cash += proceeds - TX_FEE
                    share = want / pos[0]
                    pos[1] = int(pos[1] * (1 - share))
                    pos[0] -= want
                    if pos[0] == 0:
                        del positions[c.mint]
                    fill["quote_lamports"] = str(proceeds)
                    fill["token_amount"] = str(want)
                    fill_count += 1
            fills_next.append(fill)
        pending = still

        events = []
        for c in curves:
            if slot == c.born:
                events.append({
                    "event": "CreateEvent", "mint": c.mint,
                    "creator": c.creator,
                    "virtual_quote_reserves": str(int(30 * LAMPORTS)),
                    "virtual_token_reserves": str(int(30 * LAMPORTS
                                                      / c.price)),
                    "slot": slot})
                continue
            if slot < c.born or c.dead:
                continue
            drift, intensity = c.drift(slot)
            c.price *= math.exp(drift + rng.gauss(0, 0.004))
            # Bonding-curve geometry: price ratio vs launch is the square
            # of (30 + real reserve) / 30, so reserve follows price.
            ratio = c.price / 3e-8
            c.rq = max(0.05, 30.0 * (math.sqrt(ratio) - 1.0))
            if c.price > c.peak_price:
                c.peak_price = c.price
            if rng.random() > intensity:
                continue
            is_buy = rng.random() < (0.72 if drift > 0.0004 else
                                     0.38 if drift < -0.0004 else 0.52)
            sol = rng.lognormvariate(math.log(0.25), 0.9)
            user = rng.choice(c.users)
            if c.kind == "rug" and slot - c.born > 1800 and \
                    rng.random() < 0.3:
                is_buy, user = False, c.creator
            vq = int((c.rq + 30.0) * LAMPORTS)
            events.append({
                "event": "TradeEvent", "mint": c.mint, "is_buy": is_buy,
                "user": user, "quote_amount": str(int(sol * LAMPORTS)),
                "virtual_quote_reserves": str(vq),
                "virtual_token_reserves": str(int(vq / c.price)),
                "real_quote_reserves": str(int(c.rq * LAMPORTS)),
                "slot": slot})
        if not events and not fills_next:
            continue
        marks = []
        for mint_id in positions:
            c = by_mint[mint_id]
            vq = int((c.rq + 30.0) * LAMPORTS)
            marks.append({"mint": mint_id, "slot": slot,
                          "virtual_quote_reserves": str(vq),
                          "virtual_token_reserves": str(int(vq / c.price)),
                          "real_token_reserves": "0",
                          "real_quote_reserves":
                              str(int(c.rq * LAMPORTS))})
        batch = {"type": "batch", "seq": seq, "slot": slot,
                 "events": events, "marks": marks, "fills": fills_next,
                 "account": {"cash_lamports": str(cash),
                             "positions": [
                                 {"mint": m, "token_amount": str(t),
                                  "cost_lamports": str(cost)}
                                 for m, (t, cost) in positions.items()]}}
        fills_next = []
        reply = bot.on_batch(batch)
        seq += 1
        for order in reply["orders"]:
            pending.append((slot + 2, order))
        equity = cash / LAMPORTS + sum(
            t * by_mint[m].price / LAMPORTS
            for m, (t, _c) in positions.items())
        equity_curve.append(equity)

    final = cash / LAMPORTS + sum(
        t * by_mint[m].price / LAMPORTS * 0.97
        for m, (t, _c) in positions.items())
    peak = max(equity_curve) if equity_curve else 10.0
    max_dd = 0.0
    running_peak = 0.0
    for value in equity_curve:
        running_peak = max(running_peak, value)
        if running_peak > 0:
            max_dd = max(max_dd, 1 - value / running_peak)
    return {
        "final_sol": final, "pnl_sol": final - 10.0, "fills": fill_count,
        "round_trips": len(bot.round_tripped), "peak_sol": peak,
        "retention": (final - 10.0) / (peak - 10.0) if peak > 10 else 0.0,
        "max_dd": max_dd,
    }


SCENARIOS = {
    "mixed tape": [("bounce", 26), ("fade", 22), ("chop", 14),
                   ("rocket", 8), ("rug", 10)],
    "bounce-rich": [("bounce", 44), ("fade", 12), ("chop", 8),
                    ("rocket", 6), ("rug", 6)],
    "hostile tape": [("bounce", 10), ("fade", 30), ("chop", 16),
                     ("rocket", 3), ("rug", 18)],
    "chop only": [("chop", 60)],
}


def main():
    for name, mix in SCENARIOS.items():
        rows = [run(seed, mix) for seed in (11, 23, 37)]
        for seed, row in zip((11, 23, 37), rows):
            print("%-14s seed %-3d pnl %+7.2f SOL  fills %4d  mints %2d  "
                  "peak %6.2f  retention %4.0f%%  maxDD %4.1f%%"
                  % (name, seed, row["pnl_sol"], row["fills"],
                     row["round_trips"], row["peak_sol"],
                     100 * row["retention"], 100 * row["max_dd"]))
        print("%-14s median pnl %+.2f SOL" % (
            name, statistics.median(r["pnl_sol"] for r in rows)))


if __name__ == "__main__":
    main()

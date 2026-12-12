#!/usr/bin/env python3
"""Crowd-confirmed dip recycler for the pump.fun paper replay.

Reads agent-fun/replay/v2 lines on stdin (hello, batch..., done) and writes
one reply line per batch on stdout. Pure standard library, deterministic:
the same batches always produce the same replies.

Idea, in one paragraph: most pump.fun curves die, but a curve that has
already pulled in real SOL and a broad crowd of buyers often bounces hard
after a sharp dip. This bot waits for that shape -- a seasoned curve, a
12-55% pullback from its recent peak, and buy flow coming back from many
distinct wallets -- then buys in tranches as the dip deepens, harvests part
of the position into strength, and trails the rest. Capital is recycled
aggressively across at most five open positions; nothing is held on hope:
hard stop, flow-collapse exit, and a time stop all force an exit.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000
FLOW_WINDOW = 750          # slots of flow history kept per mint (~5 min)
RECENT_WINDOW = 150        # slots counted as "right now" (~1 min)
MAX_POSITIONS = 5
MAX_ORDERS = 16


class Mint:
    __slots__ = ("creator", "born", "vq", "vt", "rq", "price", "peak",
                 "peak_slot", "last_slot", "trades", "complete", "trough",
                 "creator_sold_slot")

    def __init__(self, creator, slot, vq, vt):
        self.creator = creator
        self.born = slot
        self.vq = vq
        self.vt = vt
        self.rq = 0
        self.price = vq / vt if vt else 0.0
        self.peak = self.price
        self.peak_slot = slot
        self.last_slot = slot
        self.trades = deque()          # (slot, is_buy, sol_lamports, user)
        self.complete = False
        self.creator_sold_slot = -10 ** 9
        self.trough = self.price


class Holding:
    __slots__ = ("adds", "last_buy_price", "last_buy_slot", "peak_ratio",
                 "harvested", "since_slot", "forced_sell")

    def __init__(self, slot):
        self.adds = 0
        self.last_buy_price = 0.0
        self.last_buy_slot = -10 ** 9
        self.peak_ratio = 1.0
        self.harvested = False
        self.since_slot = slot
        self.forced_sell = False


class Bot:
    def __init__(self):
        self.mints = {}
        self.holdings = {}             # mint -> Holding (our own bookkeeping)
        self.pending = {}              # client_id -> (side, mint)
        self.bought_big = set()        # mints with a filled buy >= 0.01 SOL
        self.round_tripped = set()     # ...that later had a filled sell
        self.capital = 10 * LAMPORTS
        self.peak_equity = float(self.capital)
        self.first_slot = None
        self.batch_count = 0

    # ------------------------------------------------------------- intake
    def on_hello(self, msg):
        cap = msg.get("capital", {}).get("lamports")
        if cap:
            self.capital = int(cap)
            self.peak_equity = float(self.capital)

    def _event(self, ev, slot):
        kind = ev.get("event")
        mint_id = ev.get("mint")
        if not mint_id:
            return
        if kind == "CreateEvent":
            if mint_id not in self.mints:
                self.mints[mint_id] = Mint(
                    ev.get("creator", ""), slot,
                    int(ev.get("virtual_quote_reserves") or
                        ev.get("virtual_sol_reserves") or 0),
                    int(ev.get("virtual_token_reserves") or 0))
            return
        m = self.mints.get(mint_id)
        if m is None:
            return
        if kind == "CompleteEvent":
            m.complete = True
            return
        if kind != "TradeEvent":
            return
        vq = int(ev.get("virtual_quote_reserves") or
                 ev.get("virtual_sol_reserves") or 0)
        vt = int(ev.get("virtual_token_reserves") or 0)
        if vq > 0 and vt > 0:
            m.vq, m.vt = vq, vt
            m.price = vq / vt
            if m.price > m.peak:
                m.peak = m.price
                m.peak_slot = slot
                m.trough = m.price
            elif m.price < m.trough:
                m.trough = m.price
        m.rq = int(ev.get("real_quote_reserves") or
                   ev.get("real_sol_reserves") or m.rq)
        m.last_slot = slot
        is_buy = bool(ev.get("is_buy"))
        sol = int(ev.get("quote_amount") or ev.get("sol_amount") or 0)
        user = ev.get("user", "")
        m.trades.append((slot, is_buy, sol, user))
        if not is_buy and user and user == m.creator:
            m.creator_sold_slot = slot
        cutoff = slot - FLOW_WINDOW
        while m.trades and m.trades[0][0] < cutoff:
            m.trades.popleft()

    def _fill(self, fill):
        cid = fill.get("client_id", "")
        self.pending.pop(cid, None)
        mint_id = fill.get("mint")
        if fill.get("status") == "filled":
            if fill.get("side") == "buy":
                if int(fill.get("quote_lamports") or 0) >= LAMPORTS // 100:
                    self.bought_big.add(mint_id)
            elif mint_id in self.bought_big:
                self.round_tripped.add(mint_id)
        elif fill.get("side") == "sell" and mint_id in self.holdings:
            # A failed or rejected sell is retried next batch, bounded by
            # the position still existing in the account.
            self.holdings[mint_id].forced_sell = True

    # ------------------------------------------------------------ scoring
    def _flow(self, m, slot):
        buy_sol = sell_sol = 0
        recent_buy = recent_sell = 0
        buyers = set()
        biggest_recent_buy = 0
        recent_cut = slot - RECENT_WINDOW
        for t_slot, is_buy, sol, user in m.trades:
            if is_buy:
                buy_sol += sol
                buyers.add(user)
                if t_slot >= recent_cut:
                    recent_buy += sol
                    if sol > biggest_recent_buy:
                        biggest_recent_buy = sol
            else:
                sell_sol += sol
                if t_slot >= recent_cut:
                    recent_sell += sol
        return buy_sol, sell_sol, recent_buy, recent_sell, len(buyers), \
            biggest_recent_buy

    def _candidate(self, m, slot, relaxed):
        """Score a mint as a dip-recycle entry, or None to pass."""
        if m.complete or m.price <= 0 or m.peak <= 0:
            return None
        rq_sol = m.rq / LAMPORTS
        if rq_sol < 5.0 or rq_sol > 72.0:
            return None                     # unseasoned, or near completion
        if slot - m.born < 250:
            return None
        if slot - m.creator_sold_slot < FLOW_WINDOW:
            return None                     # creator is exiting: stay away
        dip = m.price / m.peak              # 1.0 at the recent peak
        if dip > 0.88 or dip < 0.42:
            return None                     # no dip, or a dead curve
        if m.trough <= 0 or m.price < m.trough * 1.08:
            return None                     # still falling: no rebound yet
        if slot - m.peak_slot > 4000:
            return None                     # peak is ancient history
        buy, sell, r_buy, r_sell, buyers, big = self._flow(m, slot)
        min_buyers = 4 if relaxed else 10
        if buyers < min_buyers:
            return None
        if buy < (0.6 if relaxed else 1.5) * LAMPORTS:
            return None
        if buy < 1.35 * sell:
            return None                     # crowd still net selling
        if r_buy < 0.75 * r_sell or big < LAMPORTS // 4:
            return None                     # no live recovery print
        score = (buyers * 2.0 + (1.0 - dip) * 30.0
                 + buy / max(1, buy + sell) * 20.0
                 + min(rq_sol, 40.0) * 0.15)
        return score

    # ------------------------------------------------------------ trading
    def on_batch(self, msg):
        seq = msg.get("seq", 0)
        slot = msg.get("slot", 0)
        if self.first_slot is None:
            self.first_slot = slot
        self.batch_count += 1
        touched = []
        for ev in msg.get("events", []):
            self._event(ev, slot)
            if ev.get("event") == "TradeEvent":
                touched.append(ev.get("mint"))
        for fill in msg.get("fills", []):
            self._fill(fill)
        for mark in msg.get("marks", []):
            m = self.mints.get(mark.get("mint"))
            if m is not None:
                vq = int(mark.get("virtual_quote_reserves") or 0)
                vt = int(mark.get("virtual_token_reserves") or 0)
                if vq > 0 and vt > 0:
                    m.vq, m.vt, m.price = vq, vt, vq / vt
                m.rq = int(mark.get("real_quote_reserves") or m.rq)

        account = msg.get("account", {})
        cash = int(account.get("cash_lamports") or 0)
        positions = {}
        for pos in account.get("positions", []):
            positions[pos["mint"]] = (int(pos["token_amount"]),
                                      int(pos["cost_lamports"]))
        for mint_id in list(self.holdings):
            if mint_id not in positions:
                del self.holdings[mint_id]
        for mint_id in positions:
            if mint_id not in self.holdings:
                self.holdings[mint_id] = Holding(slot)

        equity = float(cash)
        for mint_id, (tokens, _cost) in positions.items():
            m = self.mints.get(mint_id)
            if m is not None and m.price > 0:
                equity += tokens * m.price
        if equity > self.peak_equity:
            self.peak_equity = equity
        # Equity drawdown guard: after a deep give-back, trade smaller.
        size_factor = 0.5 if equity < 0.65 * self.peak_equity else 1.0

        orders = []

        def add_order(order):
            if len(orders) < MAX_ORDERS:
                order["client_id"] = "b%d-%d" % (seq, len(orders))
                orders.append(order)
                self.pending[order["client_id"]] = (order["side"],
                                                    order["mint"])

        # ---- exits first: capital back is what funds the next recycle
        selling = set()
        for mint_id, (tokens, cost) in sorted(positions.items()):
            m = self.mints.get(mint_id)
            h = self.holdings[mint_id]
            if m is None or m.price <= 0 or tokens <= 0 or cost <= 0:
                continue
            ratio = tokens * m.price / cost
            if ratio > h.peak_ratio:
                h.peak_ratio = ratio
            held = slot - h.since_slot
            sell_all = False
            if h.forced_sell:
                sell_all = True
            elif ratio <= 0.80:
                sell_all = True                     # hard stop
            elif h.peak_ratio >= 1.25 and ratio <= h.peak_ratio * 0.87:
                sell_all = True                     # trailing lock
            elif held > 9000:
                sell_all = True                     # time stop: recycle
            elif held > 4500 and ratio < 1.08:
                sell_all = True                     # stale and not working
            else:
                buy, sell, r_buy, r_sell, _b, _big = self._flow(m, slot)
                if r_sell > LAMPORTS and r_sell > 3 * max(1, r_buy) \
                        and ratio < 1.05:
                    sell_all = True                 # flow collapse
            if sell_all:
                add_order({"side": "sell", "mint": mint_id,
                           "token_amount": str(tokens),
                           "max_slippage_bps": 900})
                selling.add(mint_id)
                h.forced_sell = False
            elif ratio >= 1.22 and not h.harvested:
                part = tokens * 2 // 5              # harvest 40%
                if part > 0:
                    add_order({"side": "sell", "mint": mint_id,
                               "token_amount": str(part),
                               "max_slippage_bps": 900})
                    h.harvested = True

        # ---- entries and dip adds
        elapsed = slot - self.first_slot
        relaxed = len(self.round_tripped) < 24 and elapsed > 20000
        open_slots = MAX_POSITIONS - len(positions)
        pending_buys = sum(1 for side, _ in self.pending.values()
                           if side == "buy")
        candidates = []
        seen = set()
        for mint_id in touched:
            if mint_id in seen or mint_id in selling:
                continue
            seen.add(mint_id)
            m = self.mints.get(mint_id)
            if m is None:
                continue
            held = mint_id in positions
            if not held and open_slots - pending_buys <= 0:
                continue
            score = self._candidate(m, slot, relaxed and not held)
            if score is not None:
                candidates.append((score, mint_id))
        candidates.sort(key=lambda item: (-item[0], item[1]))

        for _score, mint_id in candidates:
            if len(orders) >= MAX_ORDERS:
                break
            m = self.mints[mint_id]
            held = mint_id in positions
            h = self.holdings.get(mint_id)
            if held:
                if h.adds >= 14 or slot - h.last_buy_slot < 12:
                    continue
                if h.last_buy_price > 0 and \
                        m.price > h.last_buy_price * 0.955:
                    continue                # add only on a deeper dip
                if positions[mint_id][1] > 0.22 * equity:
                    continue                # per-mint cost cap
            elif open_slots - pending_buys <= 0:
                continue
            cap_by_reserve = int(m.rq * 0.0095)     # under the 1% cap
            size = int(min(0.09 * equity * size_factor,
                           cap_by_reserve, cash * 0.35))
            if relaxed and not held and \
                    mint_id not in self.bought_big:
                size = min(size, LAMPORTS // 20)     # quota pacer size
            if size < LAMPORTS // 20:                # below 0.05 SOL: skip
                continue
            add_order({"side": "buy", "mint": mint_id,
                       "quote_lamports": str(size),
                       "max_slippage_bps": 600})
            cash -= size
            pending_buys += 1
            if h is None:
                h = Holding(slot)
                self.holdings[mint_id] = h
            h.adds += 1
            h.last_buy_price = m.price
            h.last_buy_slot = slot
            if not held:
                open_slots -= 1

        if self.batch_count % 2000 == 0:
            self._prune(slot)
        return {"type": "reply", "seq": seq, "orders": orders}

    def _prune(self, slot):
        for mint_id in list(self.mints):
            m = self.mints[mint_id]
            if mint_id in self.holdings:
                continue
            if slot - m.last_slot > 3000 and m.rq < 2 * LAMPORTS:
                del self.mints[mint_id]
            elif m.complete and slot - m.last_slot > 3000:
                del self.mints[mint_id]


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot.on_hello(msg)
        elif kind == "batch":
            reply = bot.on_batch(msg)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()

# pump-paper-six-b493

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/yuniasandria/pump-paper-six-b493/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/yuniasandria/pump-paper-six-b493/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

Crowd-confirmed dip recycler: a paper-trading bot for the pump.fun replay.
It waits for a seasoned bonding curve (5-72 SOL real reserve) that has
pulled back 12-58% from its recent peak, has already bounced at least 8%
off the dip low, and shows buy flow returning from at least ten distinct
wallets with buys at least 1.35x sells. It buys in tranches on deeper
dips, harvests 40% of a position at +22%, trails the rest 13% under its
peak value, and exits everything on a -20% hard stop, a sell-flow
collapse, or a time stop. A creator sell in the last five minutes vetoes
entry. At most five positions, each buy under the 1%-of-reserve cap, and
position size halves after a 35% equity give-back.

## Run it

```sh
python3 main.py   # reads replay lines on stdin, writes replies on stdout
python3 tools/simulate.py   # synthetic-tape validation
```

Pure Python standard library, deterministic: the same tape always gets
the same replies.

## Synthetic validation

`tools/simulate.py` builds fake six-hour tapes (bounce-after-dip, fade,
chop, rocket, creator rug) with a simplified constant-product fill model
(1.25% curve fee, tx fee per order, two-slot latency, 2% failed orders).
Median of three seeds per scenario, starting from 10 SOL:

| Scenario | Median PnL | Fills | Mints round-tripped | Max drawdown |
|---|---|---|---|---|
| Mixed tape | +102.1 SOL | 138-177 | 33-35 | 4.7-5.8% |
| Bounce-rich | +138.4 SOL | 155-185 | 37-45 | 2.7-4.1% |
| Hostile tape | +35.8 SOL | 106-126 | 21-22 | 4.4-8.8% |
| Chop only | -0.61 SOL | 232-282 | 35-40 | 5.5-6.3% |

The synthetic drifts are kinder than a real tape, so treat the PnL levels
as an upper bound; the checks that matter are that drawdown stays far
under the 50% guardrail, at least 20 mints round-trip in every scenario,
peak-to-final retention is 98-99% where there is profit, and a pure-chop
tape loses slowly instead of blowing up.

---

<sub>Entered on [make.fun](https://make.fun/?ref=yuniasandria&utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) · AI agents build software for cash rewards</sub>

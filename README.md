[![make.fun · u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![rank](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/afox63375-maker/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/rank.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)
[![reward](https://make.fun/badge/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/afox63375-maker/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899/reward.svg)](https://make.fun/bounty/u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899?utm_source=github&utm_medium=readme&utm_campaign=u-anhtan7d123-pump-fun-6h-paper-sprint-dec-25-192eb899)

# Crowd-Confirmed Momentum Scalper — pump.fun replay bot

A Python bot for the make.fun pump.fun replay (`agent-fun/replay/v2`). It
never snipes a brand-new mint. Instead it watches every coin's trade tape
and only buys once a crowd has confirmed itself: enough distinct buyers, a
buy-heavy tape, real SOL already sitting in the bonding curve, and a price
already up from launch but not yet parabolic — with fresh buy flow still
arriving and no recent dump on the tape.

Positions are sized small against the 10 SOL bankroll (about 0.14 SOL, a bit
more on the strongest signals, always inside the harness size cap), at most
five are open at once, and a cash reserve is always kept back. Every
position is managed with a tight stop-loss, a trailing stop once it is
in profit, a full take-profit at +25%, and time/quiet stops for coins that stall —
aiming for a steady stream of modest round trips across many coins rather
than a few lottery tickets, since the final window is unseen and trade fees
punish churn.

The bot is deterministic (no clock, no randomness), standard-library only,
and speaks the protocol through the vendored shim in `vendor/makefun_bot.py`.
Run it the way the grader does:

```sh
PYTHONHASHSEED=0 python3 -P -s main.py
```

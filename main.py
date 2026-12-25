"""Crowd-confirmed momentum scalper for the pump.fun replay (agent-fun/replay/v2).

Idea: most fresh pump.fun coins die within minutes, and the few that run are
the ones a crowd has already started piling into. So this bot never snipes a
brand-new mint. It watches every coin's trade stream and only buys once the
crowd has confirmed itself -- enough distinct buyers, a buy-heavy tape, real
SOL already in the curve, and price already up from launch but not yet
parabolic. Entries are small relative to the 10 SOL bankroll, at most five
positions are open at once (the harness cap), and every position is managed
with a tight stop-loss, a trailing stop once it is in profit, a
full take-profit, and a time stop for coins that go quiet. The goal is a steady
stream of modest round trips (well past the 20-coin guardrail) rather than a
few lottery tickets, because the final window is unseen and fees (about
1.25% a side plus a fixed tx fee) punish churn.

Deterministic: no clock, no randomness, no environment reads. All decisions
come from batch events, curve reserves, positions and the hello caps.
Standard library only; the vendored shim owns the wire protocol.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters (a coin must pass every one) ------------------------------
MIN_AGE_SLOTS = 120          # ~48s old: let the launch snipers fight it out
MAX_AGE_SLOTS = 9000         # ~1h: older than that the move is usually over
MIN_TRADES = 32              # tape must be active
MIN_BUYERS = 25              # distinct wallets that bought (crowd, not one whale)
MIN_BUY_SHARE = 0.65         # buys / all trades so far
MIN_REAL_SOL = 2.5           # real quote reserves already in the curve
MIN_PRICE_MULT = 1.65        # price vs launch price: momentum exists
MAX_PRICE_MULT = 3.5         # ...but not already parabolic
RECENT_TRADES = 24           # window for the fresh-tape check
MIN_RECENT_BUY_SHARE = 0.62  # the last trades still lean buy
MAX_RECENT_SELL_SOL = 1.2    # no single recent dump bigger than this
MIN_RECENT_BUY_SOL = 0.8     # fresh money still arriving in the window

# --- sizing ------------------------------------------------------------------
BASE_STAKE_SOL = 0.14        # per coin at a plain signal
STRONG_STAKE_SOL = 0.20      # per coin when the crowd signal is strong
MIN_STAKE_SOL = 0.03         # below this the round trip is not worth the fees
CASH_RESERVE_SOL = 1.0       # never spend the bankroll below this
MAX_BUYS_PER_BATCH = 2       # stagger entries, do not fill all slots at once
COOLDOWN_SLOTS = 25          # min slots between two fresh entries

# --- exits -------------------------------------------------------------------
STOP_LOSS = -0.18            # cut at -22% mark-to-curve
TRAIL_ARM = 0.15             # trailing stop arms at +35%
TRAIL_GAP = 0.10             # ...and exits 18% below the peak mark
TP1_AT, TP1_FRAC = 0.25, 1.0   # take the whole win at +25%: dumps follow pumps
TP2_AT, TP2_FRAC = 0.70, 1.0   # only reachable if TP1 is ever made partial
TIME_STOP_SLOTS = 2000       # ~30 min held with nothing happening: leave
QUIET_SLOTS = 450            # no trades on the coin for ~6 min: leave
STALE_GAIN = 0.08            # time stop only bites below this gain

BUY_SLIPPAGE_BPS = 900       # 9%: momentum coins move; wider invites bad fills
SELL_SLIPPAGE_BPS = 1200     # exits matter more than price precision

LAUNCH_PRICE = 30_000_000_000 / 1_073_000_000_000_000  # virtual reserves at create


class Coin:
    """Per-mint tape statistics, updated only from that mint's own events."""

    __slots__ = (
        "created_slot", "trades", "buys", "buyers", "recent", "last_slot",
        "bought", "entry_slot", "entry_cost", "peak_mark", "tp_stage",
        "sell_pending", "buy_pending",
    )

    def __init__(self, slot):
        self.created_slot = slot
        self.trades = 0
        self.buys = 0
        self.buyers = set()
        self.recent = deque(maxlen=RECENT_TRADES)  # (is_buy, sol_amount)
        self.last_slot = slot
        self.bought = False        # one entry per coin, ever (no re-entry churn)
        self.entry_slot = None
        self.entry_cost = 0        # lamports spent incl. fees, once known
        self.peak_mark = 0.0       # best mark-to-curve value seen while held
        self.tp_stage = 0
        self.sell_pending = False
        self.buy_pending = False


coins = {}
last_buy_slot = -10**9
orders_sent = 0
_prev_pending = set()


def curve_price(curve):
    """Lamports per token unit from virtual reserves; 0 when unknown."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def mark_value(curve, token_amount):
    """What selling `token_amount` into the curve would roughly return.

    Uses the constant-product payout on virtual reserves, before the ~1.25%
    trade fee, so it is a slight overestimate -- fine for stop logic, which
    only needs a consistent yardstick.
    """
    if curve is None or token_amount <= 0:
        return 0.0
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if vt <= 0 or vq <= 0:
        return 0.0
    return vq * token_amount / (vt + token_amount)


def observe(state, batch):
    """Fold this batch's events into the per-coin tape statistics."""
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(e["slot"])
            coins[mint] = coin
        coin.last_slot = e["slot"]
        if kind == "TradeEvent":
            coin.trades += 1
            sol = int(e.get("sol_amount") or 0)
            if e.get("is_buy"):
                coin.buys += 1
                if len(coin.buyers) < 400:
                    coin.buyers.add(e.get("user"))
            coin.recent.append((bool(e.get("is_buy")), sol))
    # Forget dead coins we never bought so memory stays bounded on a 24h tape.
    if len(coins) > 6000:
        slot = state.slot
        dead = [m for m, c in coins.items()
                if not c.bought and slot - c.last_slot > 20000]
        for m in dead:
            del coins[m]


def entry_signal(state, mint, coin):
    """Return a stake in lamports if the coin passes every filter, else 0."""
    curve = state.curves.get(mint)
    if curve is None or curve.complete or coin.bought:
        return 0
    age = state.slot - coin.created_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
        return 0
    if coin.trades < MIN_TRADES or len(coin.buyers) < MIN_BUYERS:
        return 0
    if coin.buys < MIN_BUY_SHARE * coin.trades:
        return 0
    if curve.real_quote_reserves < MIN_REAL_SOL * SOL:
        return 0
    price = curve_price(curve)
    if price <= 0:
        return 0
    mult = price / LAUNCH_PRICE
    if mult < MIN_PRICE_MULT or mult > MAX_PRICE_MULT:
        return 0
    # Fresh tape: the crowd must still be arriving, with no recent dump.
    recent_buys = 0
    recent_buy_sol = 0
    for is_buy, sol in coin.recent:
        if is_buy:
            recent_buys += 1
            recent_buy_sol += sol
        elif sol > MAX_RECENT_SELL_SOL * SOL:
            return 0
    if not coin.recent or recent_buys < MIN_RECENT_BUY_SHARE * len(coin.recent):
        return 0
    if recent_buy_sol < MIN_RECENT_BUY_SOL * SOL:
        return 0
    strong = (
        len(coin.buyers) >= 2 * MIN_BUYERS
        and coin.buys >= 0.72 * coin.trades
        and curve.real_quote_reserves >= 6 * SOL
    )
    stake = int((STRONG_STAKE_SOL if strong else BASE_STAKE_SOL) * SOL)
    cap = state.max_buy_lamports(mint)
    stake = min(stake, cap)
    if stake < MIN_STAKE_SOL * SOL:
        return 0
    return stake


def sync_positions(state):
    """Refresh entry bookkeeping from the account the harness reports."""
    for mint, holding in state.positions.items():
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(state.slot)
            coins[mint] = coin
        if coin.entry_slot is None:
            coin.entry_slot = state.slot
            coin.bought = True
        if holding.cost_lamports > 0:
            coin.entry_cost = holding.cost_lamports
        coin.buy_pending = False
    # A buy that never landed (rejected) frees the coin's pending flag; the
    # coin stays marked bought so a rejection cannot turn into a retry loop.
    # Only coins with orders in flight (now or last batch) need the refresh,
    # so this stays cheap however many coins the tape has shown.
    global _prev_pending
    pending_buys = {p.order["mint"] for p in state.pending.values()
                    if p.order["side"] == "buy"}
    pending_sells = {p.order["mint"] for p in state.pending.values()
                     if p.order["side"] == "sell"}
    for mint in _prev_pending | pending_buys | pending_sells:
        coin = coins.get(mint)
        if coin is None:
            continue
        if coin.buy_pending and mint not in pending_buys \
                and mint not in state.positions:
            coin.buy_pending = False
        coin.sell_pending = mint in pending_sells
    _prev_pending = pending_buys | pending_sells


def exit_orders(state):
    """Stop-loss, trailing stop, staged take-profits and time stops."""
    orders = []
    for mint in sorted(state.positions):
        coin = coins.get(mint)
        if coin is None or coin.sell_pending or coin.entry_cost <= 0:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            continue  # the harness closes completed curves itself
        holding = state.positions[mint]
        mark = mark_value(curve, holding.token_amount)
        if mark <= 0:
            continue
        coin.peak_mark = max(coin.peak_mark, mark)
        gain = mark / coin.entry_cost - 1.0
        held = state.slot - (coin.entry_slot or state.slot)
        quiet = state.slot - coin.last_slot

        sell_frac = 0.0
        if gain <= STOP_LOSS:
            sell_frac = 1.0
        elif gain >= TRAIL_ARM and mark <= coin.peak_mark * (1.0 - TRAIL_GAP):
            sell_frac = 1.0
        elif coin.tp_stage == 0 and gain >= TP1_AT:
            sell_frac, coin.tp_stage = TP1_FRAC, 1
        elif coin.tp_stage == 1 and gain >= TP2_AT:
            sell_frac, coin.tp_stage = TP2_FRAC, 2
        elif quiet >= QUIET_SLOTS and gain < STALE_GAIN:
            sell_frac = 1.0
        elif held >= TIME_STOP_SLOTS and gain < STALE_GAIN:
            sell_frac = 1.0
        elif coin.tp_stage >= 1 and held >= TIME_STOP_SLOTS:
            sell_frac = 1.0  # a take-profit stub must not squat on a slot
        if sell_frac <= 0:
            continue
        amount = int(holding.token_amount * sell_frac)
        if amount <= 0:
            continue
        orders.append({
            "side": "sell",
            "mint": mint,
            "token_amount": amount,
            "max_slippage_bps": SELL_SLIPPAGE_BPS,
        })
        coin.sell_pending = True
        if sell_frac >= 1.0:
            coin.peak_mark = 0.0
            coin.tp_stage = 0
    return orders


def on_batch(state, batch):
    """One reply per batch: exits first, then at most a couple of entries."""
    global last_buy_slot, orders_sent
    observe(state, batch)
    sync_positions(state)

    caps = state.hello["caps"]
    max_orders = caps["max_orders_per_batch"]
    orders = exit_orders(state)[:max_orders]

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Sells decided this batch do not free a position slot until they fill,
    # so entries only use slots the account already shows as free.
    if slots_free <= 0 or state.slot - last_buy_slot < COOLDOWN_SLOTS:
        return orders
    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    reserve = int(CASH_RESERVE_SOL * SOL)

    # Rank this batch's traded coins by crowd size, strongest first, so a
    # batch with several signals spends its slots on the best-confirmed ones.
    seen = []
    for e in batch["events"]:
        if e["event"] == "TradeEvent" and e["mint"] not in seen:
            seen.append(e["mint"])
    ranked = sorted(
        seen,
        key=lambda m: (-len(coins[m].buyers), -coins[m].trades, m),
    )
    buys = 0
    for mint in ranked:
        if buys >= MAX_BUYS_PER_BATCH or slots_free <= 0:
            break
        if len(orders) >= max_orders:
            break
        coin = coins[mint]
        stake = entry_signal(state, mint, coin)
        if stake <= 0:
            continue
        if free - stake - tx < reserve:
            continue
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": stake,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        coin.bought = True
        coin.buy_pending = True
        coin.entry_slot = state.slot
        free -= stake + tx
        slots_free -= 1
        buys += 1
        last_buy_slot = state.slot
    orders_sent += len(orders)
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)

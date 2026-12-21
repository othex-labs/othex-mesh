"""Play-money games for the bot (off by default; ``games`` switches the set).

Every game command needs a "!" or "/" first, so ordinary chat never starts
one. Coins, cooldowns and games in play are kept per player in the bot's
database, so they survive a restart: a DM sender by public key (a DM is
signed by it), a channel sender by name (a channel sender's key is only
guessed from a contact name, which anyone can copy), never mixed. A game
left alone for 15 minutes ends the next time its player types a game
command (a blackjack or minefield bet comes back): nothing is ever sent
unprompted. Every reply is one radio message of at most 135 characters.

A change is saved only when its reply goes out (see registry.Staged); in
the test console (``call.test``) nothing is saved.
"""

from __future__ import annotations

import copy
import math
import random
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from app.othex.bot.builtin import _join_fitting, fit
from app.othex.bot.commands import fit_fixed
from app.othex.bot.registry import CommandCall, Staged, command
from app.othex.bot.split import _safe_cut

GROUP = "games"
BUDGET = 135  # characters, and bytes: one radio message
START = 500
IDLE = 15 * 60
COOLDOWN = 30 * 60
ADMIN_MAX = 1_000_000
MAX_COINS = 1_000_000_000_000  # no balance goes past this (SQLite holds 64 bits)
REFUNDED = ("bj", "mines")  # their bets come back when they expire
rng: random.Random = secrets.SystemRandom()  # tests put a seeded Random here

GAMES = (
    "!bj <bet>",
    "!mines <bet>",
    "!roulette <bet> <pick>",
    "!rr <bet> <1-5>",
    "!ttt",
    "!work",
    "!crime",
    "!bal",
    "!top",
)


def games_line(room: int | None = None) -> str:
    """ "games: !bj <bet>, !mines <bet>, ...": every game, one radio message."""
    room = min(room or BUDGET, BUDGET)
    short = ", ".join(g.split()[0] for g in GAMES)
    return fit(fit_fixed([f"games: {', '.join(GAMES)}", f"games: {short}"], room), room)


# ---------------------------------------------------------------- players
@dataclass
class Player:
    id: str
    name: str
    coins: int = START
    data: dict = field(default_factory=dict)
    refund: int = 0  # bets given back by games that expired just now
    expired: dict[str, int] = field(default_factory=dict)  # those games and their bets

    @property
    def games(self) -> dict:
        return self.data.setdefault("games", {})

    def stake(self) -> int:
        return sum(g.get("bet", 0) for k, g in self.games.items() if k in REFUNDED)

    def credit(self, n: int) -> None:
        """Add ``n`` coins, up to the cap."""
        self.coins = min(self.coins + n, MAX_COINS)


def expire(p: Player, now: float) -> int:
    """End games idle 15 minutes; blackjack and minefield bets come back."""
    back = 0
    for kind, g in list(p.games.items()):
        if now - g.get("at", 0) >= IDLE:
            if kind in REFUNDED:
                p.expired[kind] = g.get("bet", 0)
                back += g.get("bet", 0)
            del p.games[kind]
    p.credit(back)
    return back


def _name(ctx) -> str:
    name = " ".join((ctx.sender_name or "").split()) or "?"
    return name[: _safe_cut(name, 31)]


def player_id(ctx) -> str:
    """ "key:<hex>" for a DM sender (authenticated), else "ch:<name>": a
    channel wallet goes by the name, and a name never reaches a key's wallet."""
    if ctx.is_dm and ctx.sender_key:
        return f"key:{ctx.sender_key.lower()}"
    return f"ch:{_name(ctx).lower()}"


@dataclass
class _Change:
    player: Player | None = None  # what to save (None: nothing)
    old: tuple | None = None  # its row before, to undo
    admin: bool = False  # recheck admin rights right before saving


@asynccontextmanager
async def _held(call: CommandCall) -> AsyncIterator[_Change]:
    """The games lock, held until the reply is done. The player put in the
    change is saved by the engine right before the reply goes out (never in a
    test): two quick messages cannot both spend the same coins, and a reply
    that is never sent (switched off, banned, quiet hours) costs nothing."""
    from app.othex.bot import policy, store  # here: store needs the settings, which need us

    lock = call.engine.games_lock
    await lock.acquire()
    change = _Change()
    try:
        yield change
    except BaseException:
        lock.release()
        raise
    p = change.player
    if p is None or call.test:
        if p is not None:
            call.note = "test: nothing saved"
        lock.release()
        return
    at, old = int(call.engine.wall()), change.old
    coins, data = p.coins, copy.deepcopy(p.data)

    async def save() -> tuple[str, str] | None:
        if change.admin and not _still_admin(call):
            return (policy.DENIED, "admin rights or games changed before saving")
        await store.player_put(p.id, p.name, coins, data, at)
        return None

    async def undo() -> None:
        if old is None:
            await store.player_delete(p.id)
        else:
            await store.player_put(old[0], old[1], old[2], old[3], at)

    call.staged = Staged(save=save, undo=undo, release=lock.release)


def _still_admin(call: CommandCall) -> bool:
    """The CURRENT settings still let this sender run ``!coins`` (an operator
    may have removed the admin or switched the games off while it waited)."""
    from app.othex.bot import policy, registry

    s = call.engine.settings
    return bool(
        s is not None
        and s.enabled
        and registry.is_on(s.commands, call.cmd.name)
        and policy.where_enabled(s, call.ctx)[0]
        and policy.is_admin(s, call.ctx)
    )


@asynccontextmanager
async def _player(call: CommandCall) -> AsyncIterator[Player]:
    """The sender as a player (new ones get 500 coins), with expired games
    settled; saved when the reply goes out (see :func:`_held`)."""
    from app.othex.bot import store

    async with _held(call) as change:
        pid = player_id(call.ctx)
        row = await store.player_get(pid)
        name = _name(call.ctx)
        p = Player(pid, name) if row is None else Player(pid, name, row[2], copy.deepcopy(row[3]))
        p.refund = expire(p, call.engine.wall())
        change.player, change.old = p, row
        yield p


def _say(call: CommandCall, *choices: str) -> str:
    """The first choice that fits one radio message (cut to fit if none does)."""
    room = call.one_message(BUDGET)
    return fit(fit_fixed(list(choices), room), room)


def _int(word: str) -> int | None:
    try:
        return int(word)
    except ValueError:
        return None


def _bet(word: str, coins: int, most: Callable[[int], int] = lambda b: b) -> int | str:
    """The bet ``word`` stands for ("all" is everything), or why it is
    refused ("" when it is not a bet at all). ``most`` is the most a bet can
    pay back: a bet that could lift the balance past the cap is refused."""
    n = coins if word == "all" else _int(word)
    if n is None:
        return ""
    if coins < 1:
        return "you have no coins; !work earns some"
    if n < 1:
        return "bet at least 1 coin"
    if n > coins:
        return f"you have only {coins} coins"
    if coins - n + most(n) > MAX_COINS:
        return f"the most anyone can hold is {MAX_COINS:,} coins; bet less"
    return n


def _signed(n: int) -> str:
    return f"+{n}" if n >= 0 else str(n)


def _back(p: Player) -> str:
    return f" ({p.refund} back from an expired game)" if p.refund else ""


# ---------------------------------------------------------------- coins
@command(
    "games",
    usage="!games",
    help=(
        "Play-money games on one switch: blackjack, mines, roulette, Russian roulette, "
        "ttt, work, crime, bal, top."
    ),
    budget=BUDGET,
    default_on=False,
    group=GROUP,
    prefix=True,
    no_args=True,
)
async def _games(call: CommandCall) -> str:
    return games_line(call.one_message(BUDGET))


@command(
    "bal",
    usage="!bal",
    help="Your coins. New players start with 500.",
    budget=BUDGET,
    default_on=False,
    aliases=("money",),
    group=GROUP,
    prefix=True,
    no_args=True,
)
async def _bal(call: CommandCall) -> str:
    async with _player(call) as p:
        stake = p.stake()
        text = f"you have {p.coins} coins" + (f", {stake} in play" if stake else "")
        return _say(call, text + _back(p), text)


def _wait(p: Player, kind: str, now: float) -> str:
    left = p.data.get(kind, 0) + COOLDOWN - now
    return f"{kind} again in {math.ceil(left / 60)} min" if left > 0 else ""


@command(
    "work",
    usage="!work",
    help="Earn 50 to 200 coins, once every 30 minutes.",
    budget=BUDGET,
    default_on=False,
    group=GROUP,
    prefix=True,
    no_args=True,
)
async def _work(call: CommandCall) -> str:
    async with _player(call) as p:
        now = call.engine.wall()
        wait = _wait(p, "work", now)
        if wait:
            return _say(call, f"{wait}; you have {p.coins} coins")
        pay = rng.randint(50, 200)
        p.credit(pay)
        p.data["work"] = now
        return _say(call, f"work paid {pay} coins; you have {p.coins}")


@command(
    "crime",
    usage="!crime",
    help="30% chance to win 100-500 coins, else a 50-300 fine; once every 30 minutes.",
    budget=BUDGET,
    default_on=False,
    group=GROUP,
    prefix=True,
    no_args=True,
)
async def _crime(call: CommandCall) -> str:
    async with _player(call) as p:
        now = call.engine.wall()
        wait = _wait(p, "crime", now)
        if wait:
            return _say(call, f"{wait}; you have {p.coins} coins")
        p.data["crime"] = now
        if rng.random() < 0.3:
            won = rng.randint(100, 500)
            p.credit(won)
            return _say(call, f"crime paid {won} coins; you have {p.coins}")
        lost = min(rng.randint(50, 300), p.coins)
        p.coins -= lost
        return _say(call, f"caught! fined {lost} coins; you have {p.coins}")


@command(
    "top",
    usage="!top",
    help="The 5 biggest balances.",
    budget=BUDGET,
    default_on=False,
    group=GROUP,
    prefix=True,
    no_args=True,
)
async def _top(call: CommandCall) -> str:
    from app.othex.bot import store

    now = call.engine.wall()
    board = []
    for pid, name, coins, data in await store.players_top(5):
        p = Player(pid, name, coins, data)
        expire(p, now)  # expired bets count as given back
        board.append((p.coins, name))
    if not board:
        return "top: nobody has played yet"
    board.sort(key=lambda b: -b[0])
    items = [f"{name[: _safe_cut(name, 16)]} {coins}" for coins, name in board[:5]]
    return _join_fitting("top: ", items, call.one_message(BUDGET))


@command(
    "coins",
    usage="!coins give|take|reset <name> [n]",
    help="Admins: give, take or reset coins (a name, ch:<name> or 8+ hex of the key).",
    who="admin",
    budget=BUDGET,
    default_on=False,
    group=GROUP,
)
async def _coins(call: CommandCall) -> str:
    from app.othex.bot import store

    words = call.cmd.arg.split()
    verb = words[0].lower() if words else ""
    n = _int(words[-1]) if len(words) >= 3 else None
    if verb in ("give", "take") and n is not None and n >= 0:
        n, who = min(n, ADMIN_MAX), " ".join(words[1:-1])
    elif verb == "reset" and len(words) >= 2:
        n, who = 0, " ".join(words[1:])
    else:
        return _say(
            call,
            "coins: !coins give <name> <n>, !coins take <name> <n>, !coins reset <name>",
            "coins: !coins give|take|reset <name> [n]",
        )
    async with _held(call) as change:
        found = await store.players_find(who)
        if len(found) != 1:
            why = "no player called" if not found else f"{len(found)} players called"
            hint = " (use ch:<name> or 8+ hex of the key)" if found else ""
            return _say(
                call, f"coins: {why} {who}{hint}", f"coins: {why} {who}", f"coins: {why} that"
            )
        pid, name, coins, data = found[0]
        p = Player(pid, name, coins, copy.deepcopy(data))
        expire(p, call.engine.wall())  # an expired bet comes back first
        if verb == "reset":
            p.coins, p.data = START, {}
        elif verb == "give":
            p.credit(n)
        else:
            p.coins = max(p.coins - n, 0)
        change.player, change.old, change.admin = p, found[0], True
    return _say(call, f"coins: {name} has {p.coins}", f"coins: now {p.coins}")


# ---------------------------------------------------------------- blackjack
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
SUITS = "♠♥♦♣"


def new_deck(r: random.Random) -> list[str]:
    """A shuffled deck, dealt from the front: you, you, dealer, dealer, hits."""
    deck = [rank + suit for suit in SUITS for rank in RANKS]
    r.shuffle(deck)
    return deck


def hand_value(cards: list[str]) -> int:
    """Best total: aces count 11 unless that busts."""
    total = aces = 0
    for card in cards:
        rank = card[:-1]
        aces += rank == "A"
        total += 11 if rank == "A" else 10 if rank in ("J", "Q", "K") else int(rank)
    while total > 21 and aces:
        total, aces = total - 10, aces - 1
    return total


def _natural(cards: list[str]) -> bool:
    return len(cards) == 2 and hand_value(cards) == 21


def bj_result(g: dict) -> tuple[str, int]:
    """(what happened, coins paid back) for a finished hand."""
    you, dealer, bet = g["you"], g["dealer"], g["bet"]
    yv, dv = hand_value(you), hand_value(dealer)
    if _natural(you) and _natural(dealer):
        return "push", bet
    if _natural(you):
        return "blackjack!", bet + bet * 3 // 2
    if yv > 21:
        return "bust", 0
    if _natural(dealer):
        return "dealer blackjack", 0
    if dv > 21:
        return "dealer bust", 2 * bet
    if yv > dv:
        return "you win", 2 * bet
    if yv == dv:
        return "push", bet
    return "dealer wins", 0


def _bj_show(call: CommandCall, p: Player, g: dict) -> str:
    you, up = "".join(g["you"]), g["dealer"][0]
    moves = "hit/stand/double" if len(g["you"]) == 2 and p.coins >= g["bet"] else "hit/stand"
    v = hand_value(g["you"])
    return _say(
        call,
        f"You {you} ({v}) | Dealer {up} ? | !bj {moves}",
        f"You {you}({v})|Dlr {up} ?|!bj {moves}",
    )


def _bj_end(call: CommandCall, p: Player, g: dict) -> str:
    """Dealer plays (unless you bust or someone has blackjack), then pay out."""
    you, dealer, deck = g["you"], g["dealer"], g["deck"]
    if hand_value(you) <= 21 and not _natural(you) and not _natural(dealer):
        while hand_value(dealer) < 17:  # stands on every 17
            dealer.append(deck.pop(0))
    what, paid = bj_result(g)
    p.credit(paid)
    p.games.pop("bj", None)
    net = _signed(paid - g["bet"]) if what != "push" else f"{g['bet']} back"
    y, d = "".join(you), "".join(dealer)
    yv, dv = hand_value(you), hand_value(dealer)
    end = f"{what} {net}, bal {p.coins}"
    return _say(
        call,
        f"You {y} ({yv}) | Dealer {d} ({dv}) | {end}",
        f"You {y}({yv})|Dlr {d}({dv})|{end}",
        f"{yv} vs {dv}: {end}",
    )


@command(
    "bj",
    usage="!bj <bet>",
    help="Blackjack: !bj hit, !bj stand or !bj double. Dealer stands on 17; blackjack pays 3:2.",
    budget=BUDGET,
    default_on=False,
    aliases=("blackjack",),
    group=GROUP,
    prefix=True,
)
async def _bj(call: CommandCall) -> str:
    word = (call.cmd.arg.lower().split() or [""])[0]
    async with _player(call) as p:
        now = call.engine.wall()
        g = p.games.get("bj")
        if word in ("hit", "stand", "double"):
            if g is None:
                return _say(
                    call, f"bj: no hand in play; !bj <bet> deals{_back(p)}", "bj: !bj <bet>"
                )
            g["at"] = now
            if word == "double":
                if len(g["you"]) != 2:
                    return _say(call, "bj: double only on your first two cards; hit or stand")
                if p.coins < g["bet"]:
                    return _say(call, f"bj: double needs {g['bet']} more coins; hit or stand")
                p.coins -= g["bet"]
                g["bet"] *= 2
            if word != "stand":
                g["you"].append(g["deck"].pop(0))
            if word == "hit" and hand_value(g["you"]) < 21:
                return _bj_show(call, p, g)
            return _bj_end(call, p, g)
        if g is not None:
            return _bj_show(call, p, g)
        bet = _bet(word, p.coins, lambda b: 3 * b)  # a double pays 4x twice the bet
        if isinstance(bet, str):
            return _say(
                call,
                f"bj: {bet}" if bet else "bj: !bj <bet> deals, then !bj hit, stand or double",
            )
        deck = new_deck(rng)
        g = {"at": now, "bet": bet, "you": deck[:2], "dealer": deck[2:4], "deck": deck[4:]}
        p.coins -= bet
        p.games["bj"] = g
        if _natural(g["you"]) or _natural(g["dealer"]):
            return _bj_end(call, p, g)
        return _bj_show(call, p, g)


# ---------------------------------------------------------------- minefield
CELLS = 16


def mines_multiplier(mines: int, dug: int) -> float:
    """0.97 x the true odds of digging ``dug`` safe cells in a row (shown only)."""
    return 0.97 * math.comb(CELLS, dug) / math.comb(CELLS - mines, dug)


def mines_pay(bet: int, mines: int, dug: int) -> int:
    """What cashing out pays, in whole coins (rounded down): integers only."""
    return bet * 97 * math.comb(CELLS, dug) // (100 * math.comb(CELLS - mines, dug))


def _grid(dug: list[int], numbers: bool) -> str:
    """The 4x4 field, dug cells as "o": "1 2 o 4|5 6 7 8|..." or "..o.|....|..."."""
    cells = ["o" if c in dug else (str(c) if numbers else ".") for c in range(1, CELLS + 1)]
    sep = " " if numbers else ""
    return "|".join(sep.join(cells[r : r + 4]) for r in range(0, CELLS, 4))


def _mines_show(call: CommandCall, g: dict, lead: str = "") -> str:
    bet, n, dug = g["bet"], len(g["mines"]), g["dug"]
    now_x, next_x = mines_multiplier(n, len(dug)), mines_multiplier(n, len(dug) + 1)
    nxt = f"next x{next_x:.2f} ({mines_pay(bet, n, len(dug) + 1)})"
    if not dug:
        return _say(
            call,
            f"mines: {n} hidden in 16 cells, bet {bet} | !mines <1-16> digs, {nxt}",
            f"{n} mines, bet {bet}: !mines <1-16>, {nxt}",
        )
    now = f"x{now_x:.2f} = {mines_pay(bet, n, len(dug))}"
    return _say(
        call,
        f"{lead}{_grid(dug, True)} | {now} | {nxt} | !mines <cell> or cash",
        f"{lead}{_grid(dug, False)} | {now} | {nxt} | !mines <cell>/cash",
        f"{lead}{now}, {nxt}, !mines <cell>/cash",
    )


def _mines_cash(call: CommandCall, p: Player, g: dict, lead: str = "cashed") -> str:
    p.games.pop("mines", None)
    bet = g["bet"]
    if not g["dug"]:
        p.credit(bet)
        return _say(call, f"mines: called off, {bet} back, bal {p.coins}")
    mult = mines_multiplier(len(g["mines"]), len(g["dug"]))
    win = mines_pay(bet, len(g["mines"]), len(g["dug"]))
    p.credit(win)
    return _say(call, f"{lead} x{mult:.2f}: {win} coins ({_signed(win - bet)}), bal {p.coins}")


@command(
    "mines",
    usage="!mines <bet> [1-5]",
    help="Minefield, 4x4 grid, 1-5 mines (default 3): !mines <1-16> digs, !mines cash cashes out.",
    budget=BUDGET,
    default_on=False,
    aliases=("minefield",),
    group=GROUP,
    prefix=True,
)
async def _mines(call: CommandCall) -> str:
    words = call.cmd.arg.lower().split()
    async with _player(call) as p:
        now = call.engine.wall()
        g = p.games.get("mines")
        if g is not None:
            g["at"] = now
            if not words:
                return _mines_show(call, g)
            if words[0] == "cash":
                return _mines_cash(call, p, g)
            cell = _int(words[0]) if len(words) == 1 else None
            if cell is None or not 1 <= cell <= CELLS:
                return _say(call, "mines: finish this one first: !mines <cell 1-16> or cash")
            if cell in g["dug"]:
                return _mines_show(call, g, f"{cell} is dug already | ")
            if cell in g["mines"]:
                p.games.pop("mines", None)
                where = ",".join(str(m) for m in g["mines"])
                bal = f"-{g['bet']}, bal {p.coins}"
                return _say(
                    call, f"BOOM, a mine at {cell}! Mines {where} | {bal}", f"BOOM at {cell}: {bal}"
                )
            g["dug"].append(cell)
            if len(g["dug"]) == CELLS - len(g["mines"]):
                return _mines_cash(call, p, g, "all safe cells dug!")
            return _mines_show(call, g, "safe! ")
        if words and "mines" in p.expired:
            # "!mines 7" meant a cell of the field that just expired: never a new 7-coin bet.
            back = f"{p.expired['mines']} back, bal {p.coins}"
            return _say(
                call,
                f"mines: your field expired ({back}); !mines <bet> starts a new one",
                f"mines: field expired, {back}; !mines <bet>",
            )
        if words[:1] == ["cash"]:
            return _say(call, f"mines: no game in play{_back(p)}", "mines: no game in play")
        if not words:
            return _say(
                call,
                "mines: !mines <bet> [1-5 mines], then !mines <1-16> digs, !mines cash cashes out",
                "mines: !mines <bet> [1-5], !mines <1-16>, !mines cash",
            )
        typed = _int(words[1]) if len(words) > 1 else 3
        n = typed if typed is not None and 1 <= typed <= 5 else 0
        # The most a field pays: every safe cell dug.
        bet = _bet(words[0], p.coins, lambda b: mines_pay(b, n, CELLS - n))
        if isinstance(bet, str):
            return _say(call, f"mines: {bet}" if bet else "mines: !mines <bet> [1-5 mines]")
        if not n:
            return _say(call, "mines: 1 to 5 mines, e.g. !mines 50 3")
        g = {"at": now, "bet": bet, "mines": sorted(rng.sample(range(1, CELLS + 1), n)), "dug": []}
        p.coins -= bet
        p.games["mines"] = g
        return _mines_show(call, g)


# ---------------------------------------------------------------- roulette
RED = frozenset({1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36})
PICKS = ("red", "black", "odd", "even", "low", "high")


def roulette_payout(pick: str, n: int) -> int:
    """How many times the bet comes back on a European wheel (0 = lost)."""
    if pick.isdigit():
        return 36 if int(pick) == n else 0
    if n == 0:
        return 0
    hit = {
        "red": n in RED,
        "black": n not in RED,
        "odd": n % 2 == 1,
        "even": n % 2 == 0,
        "low": n <= 18,
        "high": n >= 19,
    }[pick]
    return 2 if hit else 0


def _pick(word: str) -> str | None:
    if word in PICKS:
        return word
    n = _int(word) if word.isdigit() else None
    return str(n) if n is not None and 0 <= n <= 36 else None


@command(
    "roulette",
    usage="!roulette <bet> <pick>",
    help=(
        "European wheel: red, black, odd, even, low 1-18 or high 19-36 pay 1:1; "
        "a number 0-36, 35:1."
    ),
    budget=BUDGET,
    default_on=False,
    group=GROUP,
    prefix=True,
)
async def _roulette(call: CommandCall) -> str:
    words = call.cmd.arg.lower().split()
    if len(words) != 2:
        return _say(
            call,
            "roulette: !roulette <bet> <pick>: red, black, odd, even, low 1-18, high 19-36 "
            "pay 1:1, a number 0-36 pays 35:1",
            "roulette: !roulette <bet> red/black/odd/even/low/high 1:1, or 0-36 35:1",
            "roulette: !roulette <bet> <red|black|odd|even|low|high|0-36>",
        )
    if words[0] in PICKS:
        words.reverse()  # "!roulette red 50" works too
    pick = _pick(words[1])
    if pick is None:
        return _say(call, "roulette: pick red, black, odd, even, low, high or 0-36")
    async with _player(call) as p:
        most = 36 if pick.isdigit() else 2
        bet = _bet(words[0], p.coins, lambda b: most * b)
        if isinstance(bet, str):
            return _say(call, f"roulette: {bet}" if bet else "roulette: !roulette <bet> <pick>")
        n = rng.randrange(37)
        paid = bet * roulette_payout(pick, n)
        p.coins -= bet
        p.credit(paid)
        color = "green" if n == 0 else "red" if n in RED else "black"
        return _say(call, f"{n} {color} | {pick}: {_signed(paid - bet)}, bal {p.coins}")


# ---------------------------------------------------------------- russian roulette
RR_PERCENT = {1: 110, 2: 125, 3: 200, 4: 400, 5: 600}  # what living pays, % of the bet


@command(
    "rr",
    usage="!rr <bet> <1-5>",
    help="Russian roulette with 1 to 5 bullets in 6 chambers; live and win x1.10, 1.25, 2, 4 or 6.",
    budget=BUDGET,
    default_on=False,
    group=GROUP,
    prefix=True,
)
async def _rr(call: CommandCall) -> str:
    words = call.cmd.arg.lower().split()
    bullets = _int(words[1]) if len(words) == 2 else 1 if len(words) == 1 else None
    if not words or bullets not in RR_PERCENT:
        return _say(
            call,
            "rr: !rr <bet> <bullets 1-5>; live and win x1.10, x1.25, x2, x4 or x6",
            "rr: !rr <bet> <1-5>",
        )
    async with _player(call) as p:
        pct = RR_PERCENT[bullets]
        bet = _bet(words[0], p.coins, lambda b: b * pct // 100)
        if isinstance(bet, str):
            return _say(call, f"rr: {bet}" if bet else "rr: !rr <bet> <1-5>")
        if rng.randrange(6) < bullets:
            p.coins -= bet
            return _say(call, f"BANG. {bullets} of 6 loaded: -{bet}, bal {p.coins}")
        paid = bet * pct // 100
        p.coins -= bet
        p.credit(paid)
        return _say(
            call,
            f"click. {bullets} of 6 loaded, you live: x{pct / 100:.2f} = {paid} "
            f"({_signed(paid - bet)}), bal {p.coins}",
            f"click, you live: {_signed(paid - bet)}, bal {p.coins}",
        )


# ---------------------------------------------------------------- tic-tac-toe
LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))
TTT_WIN, TTT_DRAW = 50, 10


def ttt_board(b: str) -> str:
    """ "X O 3|4 X 6|7 8 O": free cells show their number."""
    cells = [c if c != "." else str(i + 1) for i, c in enumerate(b)]
    return "|".join(" ".join(cells[r : r + 3]) for r in range(0, 9, 3))


def ttt_winner(b: str) -> str | None:
    for a, m, c in LINES:
        if b[a] != "." and b[a] == b[m] == b[c]:
            return b[a]
    return None


def ttt_move(b: str, r: random.Random) -> int:
    """A decent move, not a perfect one: win, block, the center, a corner."""
    free = [i for i, c in enumerate(b) if c == "."]
    for mark in ("O", "X"):
        for i in free:
            if ttt_winner(b[:i] + mark + b[i + 1 :]) == mark:
                return i
    if 4 in free:
        return 4
    corners = [i for i in (0, 2, 6, 8) if i in free]
    return r.choice(corners or free)


@command(
    "ttt",
    usage="!ttt",
    help="Tic-tac-toe against the bot, you are X: !ttt <1-9> moves. A win pays 50 coins, a draw 10.",
    budget=BUDGET,
    default_on=False,
    aliases=("tictactoe",),
    group=GROUP,
    prefix=True,
)
async def _ttt(call: CommandCall) -> str:
    words = call.cmd.arg.lower().split()
    async with _player(call) as p:
        g = p.games.get("ttt")
        if g is None or words[:1] == ["new"]:
            g = p.games["ttt"] = {"at": 0, "board": "." * 9}
            words = words[1:] if words[:1] == ["new"] else words
        g["at"] = call.engine.wall()
        b = g["board"]
        if not words:
            return _say(call, f"{ttt_board(b)} | you are X: !ttt <1-9>")
        cell = _int(words[0])
        if cell is None or not 1 <= cell <= 9:
            return _say(call, f"{ttt_board(b)} | pick a cell 1-9")
        if b[cell - 1] != ".":
            return _say(call, f"{ttt_board(b)} | {cell} is taken, pick a free cell")
        b = b[: cell - 1] + "X" + b[cell:]
        took = ""
        if not ttt_winner(b) and "." in b:
            i = ttt_move(b, rng)
            b = b[:i] + "O" + b[i + 1 :]
            took = f"I took {i + 1}"
        g["board"] = b
        win = ttt_winner(b)
        if win is None and "." in b:
            return _say(call, f"{ttt_board(b)} | {took}, your move", f"{ttt_board(b)} | {took}")
        del p.games["ttt"]
        if win == "O":
            return _say(call, f"{ttt_board(b)} | {took} and win")
        prize, what = (TTT_WIN, "you win!") if win == "X" else (TTT_DRAW, "draw,")
        p.credit(prize)
        return _say(call, f"{ttt_board(b)} | {what} +{prize}, bal {p.coins}")

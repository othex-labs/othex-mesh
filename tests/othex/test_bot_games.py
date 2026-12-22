"""Tests for the bot's play-money games (app/othex/bot/games.py). No radio."""

from __future__ import annotations

import asyncio
import random

import pytest

from app.othex.bot import games, policy, store
from app.othex.bot.split import blen, prefix_bytes
from tests.othex.test_bot import ADA, BOB, EVE, bot_db, chan, dm, make_engine, on_settings

__all__ = ["bot_db"]  # the fixture, imported for these tests

NO_GAPS = {
    "global_seconds": 0,
    "per_user_seconds": 0,
    "per_channel_seconds": 0,
    "tx_spacing_seconds": 0,
    "tx_delay_ms": 0,
}
T0 = 1_800_000_000.0
EMOJI_NAME = "🦊" * 7 + "Ada"  # 31 bytes, the longest sender name
LONG_RADIO = "Othex Base Station Longest Name"  # 31 bytes
assert blen(EMOJI_NAME) == 31 and blen(LONG_RADIO) == 31


class Rig(random.Random):
    """A random source that answers what the test says."""

    def __init__(self, **values) -> None:
        super().__init__(1)
        self.values = values

    def randint(self, a, b):
        return self.values.get("randint", a)

    def random(self):
        return self.values.get("random", 0.5)

    def randrange(self, *args, **kwargs):
        return self.values.get("randrange", 0)

    def sample(self, population, k, **kwargs):
        return list(self.values["sample"])[:k]

    def choice(self, seq):
        return seq[0]


class Table:
    """An engine with the games on, a wall clock the test moves, and the
    replies the bot sent (each checked to be one radio message)."""

    def __init__(self, *, radio=LONG_RADIO, games_on=True, **settings) -> None:
        commands = {"games": True} if games_on else {}
        s = on_settings(commands=commands, limits=NO_GAPS, **settings)
        self.eng, self.clock, self.sent = make_engine(s, name=radio)
        self.radio = radio
        self.now = T0
        self.eng.wall = lambda: self.now

    async def say(self, text, sender="Ada", key=ADA, *, private=False):
        before = len(self.sent)
        ctx = dm(text, key=key, sender=sender) if private else chan(text, sender, key)
        out = await self.eng.process(ctx)
        new = self.sent[before:]
        for c, text_sent in new:
            pre = 0 if c.is_dm else prefix_bytes(self.radio, is_channel=True)
            assert blen(text_sent) + pre <= 155, text_sent
        return out, [t.split("bot: ", 1)[1] for _, t in new]

    async def one(self, text, sender="Ada", key=ADA, *, private=False) -> str:
        out, replies = await self.say(text, sender, key, private=private)
        assert out is not None and out.decision == policy.REPLIED, (text, out)
        assert len(replies) == 1, replies
        assert len(replies[0]) <= games.BUDGET and blen(replies[0]) <= games.BUDGET
        return replies[0]


async def coins(player="ch:ada") -> int:
    """A wallet's coins: "ch:<name>" on a channel, "key:<hex>" by DM."""
    row = await store.player_get(player)
    assert row is not None
    return row[2]


async def nobody_played() -> None:
    assert await store.players_top(100) == []


_SHUFFLE = games.new_deck  # the real one (tests swap games.new_deck)


def deck(*cards: str) -> list[str]:
    rest = [c for c in _SHUFFLE(random.Random(7)) if c not in cards]
    return [*cards, *rest]


def rig_deck(monkeypatch, *cards: str) -> None:
    monkeypatch.setattr(games, "new_deck", lambda r: deck(*cards))


# --------------------------------------------------------------- fits one message
class TestOneMessage:
    SCRIPT = (
        "!games",
        "!help games",
        "!bal",
        "!money",
        "!work",
        "!work",
        "!crime",
        "!crime",
        "!top",
        "!bj",
        "!bj 999999",
        "!bj 100",
        "!bj hit",
        "!bj",
        "!bj stand",
        "!bj hit",
        "!mines",
        "!mines 50 9",
        "!mines 50 5",
        "!mines 7",
        "!mines 7",
        "!mines 8",
        "!mines 99",
        "!mines cash",
        "!mines cash",
        "!roulette",
        "!roulette 10 purple",
        "!roulette 10 red",
        "!roulette 10 17",
        "!rr",
        "!rr 10 9",
        "!rr 10 5",
        "!rr all 1",
        "!ttt",
        "!ttt 1",
        "!ttt 1",
        "!ttt 0",
        "!ttt 9",
        "!ttt new",
        "!bal",
    )

    @pytest.mark.parametrize("private", [False, True])
    async def test_every_reply_fits_with_longest_names(self, bot_db, monkeypatch, private):
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3, 4, 5], randrange=0, randint=200))
        rig_deck(monkeypatch, "10♠", "6♥", "9♣", "7♦", "2♠")
        t = Table()
        # The worst case on a channel: a 31-byte radio name and a 31-byte sender.
        room = t.eng._room(chan("x", EMOJI_NAME, ADA))
        assert room < games.BUDGET
        for text in self.SCRIPT:
            reply = await t.one(text, EMOJI_NAME, ADA, private=private)
            assert blen(reply) <= (games.BUDGET if private else room), (text, reply)

    async def test_long_names_fill_the_whole_message(self, bot_db, monkeypatch):
        """With a short radio name the 135-character cap is what binds."""
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3], randrange=5))
        t = Table(radio="B")
        for text in ("!bal", "!mines 5", "!mines 9", "!roulette", "!rr 10 5", "!games"):
            assert len(await t.one(text, "Al", ADA)) <= 135

    async def test_games_line_full_and_short(self):
        assert games.games_line().startswith("games: !bj <bet>, !mines <bet>")
        assert len(games.games_line()) <= 135
        short = games.games_line(60)
        assert short.startswith("games: !bj, !mines,") and blen(short) <= 60


# --------------------------------------------------------------- coins
class TestCoins:
    async def test_new_players_start_with_500(self, bot_db):
        t = Table()
        assert await t.one("!bal") == "you have 500 coins"
        assert await t.one("!money", "Bob", BOB) == "you have 500 coins"
        assert await coins() == 500

    async def test_dm_wallets_by_key_channel_wallets_by_name(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randint=120))
        t = Table()
        await t.one("!work", "Ada", ADA, private=True)
        assert await coins(f"key:{ADA}") == 620
        # A DM wallet follows the key, whatever the name.
        assert await t.one("!bal", "Ada (new radio)", ADA, private=True) == "you have 620 coins"
        # On a channel the wallet is the name's, even when the core app matched
        # the name to Ada's contact key: never her DM wallet.
        assert await t.one("!bal", "Ada", ADA) == "you have 500 coins"
        assert await t.one("!bal", "ADA", None) == "you have 500 coins"  # same name, any case
        await t.one("!work", "Cy", None)
        assert await coins("ch:cy") == 620
        assert await coins(f"key:{ADA}") == 620

    async def test_a_copied_name_cannot_play_a_dm_game(self, bot_db, monkeypatch):
        """Review: another radio named Ada on a channel never reaches Ada's DM bet."""
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        t = Table(dm_allow=[ADA])
        await t.one("!mines all", "Ada", ADA, private=True)
        assert await coins(f"key:{ADA}") == 0
        reply = await t.one("!mines 1", "Ada", ADA)  # the impostor, key guessed from the name
        assert reply.startswith("mines: ")  # a new 1-coin field of its own, not a dig
        assert await coins("ch:ada") == 499
        row = await store.player_get(f"key:{ADA}")
        assert row is not None and row[3]["games"]["mines"]["dug"] == []

    async def test_commands_need_the_prefix(self, bot_db):
        t = Table()
        for text in ("bal", "work", "top", "bj 50", "games", "Top Dog is here"):
            out, replies = await t.say(text)
            assert replies == [], text
        await nobody_played()

    async def test_games_are_off_by_default(self, bot_db):
        t = Table(games_on=False)
        for text in ("!bal", "!bj 50", "!games"):
            out, replies = await t.say(text)
            assert replies == [] and (out is None or out.decision != policy.REPLIED)
        await nobody_played()

    async def test_work_cooldown_says_how_long(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randint=75))
        t = Table()
        assert await t.one("!work") == "work paid 75 coins; you have 575"
        t.now += 60
        assert await t.one("!work") == "work again in 29 min; you have 575 coins"
        t.now += 29 * 60 - 1
        assert await t.one("!work") == "work again in 1 min; you have 575 coins"
        t.now += 1
        assert await t.one("!work") == "work paid 75 coins; you have 650"

    async def test_work_pays_50_to_200(self, bot_db, monkeypatch):
        seen = []

        class Spy(Rig):
            def randint(self, a, b):
                seen.append((a, b))
                return b

        monkeypatch.setattr(games, "rng", Spy())
        t = Table()
        assert await t.one("!work") == "work paid 200 coins; you have 700"
        assert seen == [(50, 200)]

    async def test_crime_win_lose_floor_and_cooldown(self, bot_db, monkeypatch):
        t = Table()
        monkeypatch.setattr(games, "rng", Rig(random=0.29, randint=100))
        assert await t.one("!crime") == "crime paid 100 coins; you have 600"
        assert await t.one("!crime") == "crime again in 30 min; you have 600 coins"
        t.now += 30 * 60
        monkeypatch.setattr(games, "rng", Rig(random=0.3, randint=300))
        assert await t.one("!crime") == "caught! fined 300 coins; you have 300"
        await store.player_put("ch:ada", "Ada", 40, {}, int(t.now))
        t.now += 30 * 60
        assert await t.one("!crime") == "caught! fined 40 coins; you have 0"
        assert await coins() == 0
        # Work and crime cool down on their own.
        monkeypatch.setattr(games, "rng", Rig(randint=50))
        assert await t.one("!work") == "work paid 50 coins; you have 50"

    async def test_bets_are_checked(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randrange=2, sample=[1, 2, 3]))
        t = Table()
        assert await t.one("!bj 0") == "bj: bet at least 1 coin"
        assert await t.one("!bj -5") == "bj: bet at least 1 coin"
        assert await t.one("!bj 501") == "bj: you have only 500 coins"
        assert (await t.one("!bj lots")).startswith("bj: !bj <bet> deals")
        assert await t.one("!mines 0") == "mines: bet at least 1 coin"
        assert await t.one("!mines 50 6") == "mines: 1 to 5 mines, e.g. !mines 50 3"
        assert await t.one("!mines 50 0") == "mines: 1 to 5 mines, e.g. !mines 50 3"
        assert await t.one("!roulette 501 red") == "roulette: you have only 500 coins"
        assert (await t.one("!roulette 10 37")).startswith("roulette: pick red, black")
        assert (await t.one("!rr 10 6")).startswith("rr: !rr <bet>")
        assert (await t.one("!rr 10 0")).startswith("rr: !rr <bet>")
        assert await coins() == 500
        # "all" bets everything; then there is nothing left to bet.
        assert await t.one("!roulette all red") == "2 black | red: -500, bal 0"
        assert await t.one("!rr 1 1") == "rr: you have no coins; !work earns some"

    async def test_leaderboard_top_5(self, bot_db):
        t = Table()
        assert await t.one("!top") == "top: nobody has played yet"
        for i, n in enumerate([300, 900, 50, 700, 1200, 10, 640]):
            await store.player_put(f"ch:p{i}", f"P{i}", n, {}, int(T0))
        assert await t.one("!top") == "top: P4 1200, P1 900, P3 700, P6 640, P0 300"

    async def test_leaderboard_counts_expired_bets_as_back(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "10♠", "6♥", "9♣", "7♦")
        t = Table()
        await t.one("!bj 400")
        await store.player_put("ch:bo", "Bo", 300, {}, int(T0))
        assert await t.one("!top") == "top: Bo 300, Ada 100"
        t.now += games.IDLE
        assert await t.one("!top") == "top: Ada 500, Bo 300"

    async def test_an_expired_bet_counts_even_outside_the_top(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "10♠", "6♥", "9♣", "7♦")
        t = Table()
        await t.one("!bj 450")
        for i in range(6):
            await store.player_put(f"ch:p{i}", f"P{i}", 400 + i, {}, int(T0))
        t.now += games.IDLE
        assert (await t.one("!top", "Bo", None)).startswith("top: Ada 500, P5 405")

    async def test_admin_finds_any_player(self, bot_db):
        """Review: the search covers every row, not the richest few thousand."""
        t = Table(admins=[BOB])
        async with store._db().tx() as conn:
            await store._ensure(conn)
            await conn.executemany(
                "INSERT INTO othex_bot_players (player, name, coins, data, updated_at) "
                "VALUES (?, ?, 1000, '{}', 0)",
                [(f"ch:p{i}", f"P{i}") for i in range(6000)],
            )
        await store.player_put("ch:zoe", "Zoe", 1, {}, int(T0))
        assert await t.one("!coins give Zoe 5", "Bob", BOB, private=True) == "coins: Zoe has 6"

    async def test_admin_coins(self, bot_db, monkeypatch):
        t = Table(admins=[BOB])
        await t.one("!bal", "Ada", ADA)
        assert await t.one("!coins give ada 250", "Bob", BOB, private=True) == "coins: Ada has 750"
        assert await t.one("!coins take Ada 1000", "Bob", BOB, private=True) == "coins: Ada has 0"
        assert await t.one("!coins reset Ada", "Bob", BOB, private=True) == "coins: Ada has 500"
        assert await t.one("!coins give Zed 5", "Bob", BOB, private=True) == (
            "coins: no player called Zed"
        )
        assert (await t.one("!coins", "Bob", BOB, private=True)).startswith("coins: !coins give")
        assert await coins() == 500
        # Ada by DM too: her name is now two wallets, told apart by id or key.
        await t.one("!bal", "Ada", ADA, private=True)
        assert await t.one("!coins give Ada 5", "Bob", BOB, private=True) == (
            "coins: 2 players called Ada (use ch:<name> or 8+ hex of the key)"
        )
        assert await t.one(f"!coins give {ADA[:8]} 5", "Bob", BOB, private=True) == (
            "coins: Ada has 505"
        )
        assert await t.one("!coins give ch:ada 7", "Bob", BOB, private=True) == (
            "coins: Ada has 507"
        )
        assert await coins(f"key:{ADA}") == 505 and await coins() == 507

    async def test_admin_take_returns_an_expired_bet_first(self, bot_db, monkeypatch):
        """Review: an expired mines bet comes back before an admin adjusts."""
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        t = Table(admins=[BOB])
        await t.one("!mines 400")
        t.now += games.IDLE
        assert await t.one("!coins take Ada 200", "Bob", BOB, private=True) == "coins: Ada has 300"
        row = await store.player_get("ch:ada")
        assert row is not None and row[2] == 300 and "mines" not in row[3].get("games", {})
        assert await t.one("!bal") == "you have 300 coins"  # no second refund

    async def test_admin_give_stops_at_the_cap(self, bot_db):
        t = Table(admins=[BOB])
        await store.player_put("ch:ada", "Ada", games.MAX_COINS - 10, {}, int(T0))
        reply = await t.one("!coins give Ada 1000", "Bob", BOB, private=True)
        assert reply == f"coins: Ada has {games.MAX_COINS}"

    async def test_a_removed_admin_saves_nothing(self, bot_db):
        """Review: the admin check is made again under the games lock."""
        t = Table(admins=[BOB])
        await t.one("!bal")
        async with t.eng.games_lock:
            task = asyncio.create_task(t.say("!coins give Ada 999", "Bob", BOB, private=True))
            await asyncio.sleep(0.05)  # Bob's command waits for the lock
            t.eng.settings = on_settings(commands={"games": True}, limits=NO_GAPS, admins=[])
        out, replies = await task
        assert out is not None and out.decision == policy.DENIED and replies == []
        assert await coins() == 500

    async def test_admin_coins_refused_for_others(self, bot_db):
        t = Table(admins=[BOB], dm_allow=[ADA, EVE])
        await t.one("!bal", "Ada", ADA)
        out, replies = await t.say("!coins give Ada 999", "Ada", ADA, private=True)
        assert out is not None and out.decision == policy.DENIED
        assert not any("has" in r for r in replies)
        out, replies = await t.say("!coins give Ada 999", "Eve", EVE, private=True)
        assert out is not None and out.decision == policy.DENIED
        # Admin commands are never taken from a channel, even from an admin.
        out, replies = await t.say("!coins give Ada 999", "Bob", BOB)
        assert replies == [] and (out is None or out.decision != policy.REPLIED)
        assert await coins() == 500


# --------------------------------------------------------------- blackjack
class TestBlackjack:
    async def test_stand_dealer_draws_to_17(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "K♠", "7♥", "9♣", "5♦", "2♠", "3♥")
        t = Table()
        assert await t.one("!bj 100") == "You K♠7♥ (17) | Dealer 9♣ ? | !bj hit/stand/double"
        assert await coins() == 400  # the bet is held
        assert await t.one("!bj") == "You K♠7♥ (17) | Dealer 9♣ ? | !bj hit/stand/double"
        assert await t.one("!bj stand") == (
            "You K♠7♥ (17) | Dealer 9♣5♦2♠3♥ (19) | dealer wins -100, bal 400"
        )
        assert await t.one("!bj stand") == "bj: no hand in play; !bj <bet> deals"

    async def test_dealer_stands_on_soft_17(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "10♠", "8♥", "A♣", "6♦", "2♠")
        t = Table()
        await t.one("!bj 100")
        assert await t.one("!bj stand") == (
            "You 10♠8♥ (18) | Dealer A♣6♦ (17) | you win +100, bal 600"
        )

    async def test_dealer_busts(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "10♠", "2♥", "10♣", "6♦", "9♠")
        t = Table()
        await t.one("!bj 50")
        assert await t.one("!bj stand") == (
            "You 10♠2♥ (12) | Dealer 10♣6♦9♠ (25) | dealer bust +50, bal 550"
        )

    async def test_blackjack_pays_3_to_2(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "A♠", "K♥", "9♣", "7♦")
        t = Table()
        assert await t.one("!bj 100") == (
            "You A♠K♥ (21) | Dealer 9♣7♦ (16) | blackjack! +150, bal 650"
        )
        assert await coins() == 650

    async def test_both_blackjack_push_and_dealer_blackjack(self, bot_db, monkeypatch):
        t = Table()
        rig_deck(monkeypatch, "A♠", "K♥", "A♣", "Q♦")
        assert (await t.one("!bj 100")).endswith("push 100 back, bal 500")
        rig_deck(monkeypatch, "9♠", "K♥", "A♣", "Q♦")
        assert (await t.one("!bj 100")).endswith("dealer blackjack -100, bal 400")

    async def test_hit_then_bust(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "10♠", "6♥", "10♣", "7♦", "2♠", "K♥")
        t = Table()
        await t.one("!bj 100")
        assert await t.one("!bj hit") == "You 10♠6♥2♠ (18) | Dealer 10♣ ? | !bj hit/stand"
        assert await t.one("!bj double") == "bj: double only on your first two cards; hit or stand"
        assert await t.one("!bj hit") == (
            "You 10♠6♥2♠K♥ (28) | Dealer 10♣7♦ (17) | bust -100, bal 400"
        )

    async def test_hit_to_21_stands(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "10♠", "6♥", "10♣", "8♦", "5♠")
        t = Table()
        await t.one("!bj 100")
        assert await t.one("!bj hit") == (
            "You 10♠6♥5♠ (21) | Dealer 10♣8♦ (18) | you win +100, bal 600"
        )

    async def test_double(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "5♠", "6♥", "10♣", "7♦", "10♠")
        t = Table()
        await t.one("!bj 100")
        assert await t.one("!bj double") == (
            "You 5♠6♥10♠ (21) | Dealer 10♣7♦ (17) | you win +200, bal 700"
        )

    async def test_double_needs_the_coins(self, bot_db, monkeypatch):
        rig_deck(monkeypatch, "5♠", "6♥", "10♣", "7♦", "10♠")
        t = Table()
        await t.one("!bj 300")
        assert await t.one("!bj") == "You 5♠6♥ (11) | Dealer 10♣ ? | !bj hit/stand"
        assert await t.one("!bj double") == "bj: double needs 300 more coins; hit or stand"

    def test_hand_values(self):
        assert games.hand_value(["A♠", "A♥", "9♣"]) == 21
        assert games.hand_value(["A♠", "K♥", "5♣"]) == 16
        assert games.hand_value(["K♠", "Q♥", "J♣"]) == 30
        d = games.new_deck(random.Random(3))
        assert len(d) == len(set(d)) == 52


# --------------------------------------------------------------- minefield
class TestMines:
    async def test_dig_and_cash(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        t = Table()
        assert await t.one("!mines 100") == (
            "mines: 3 hidden in 16 cells, bet 100 | !mines <1-16> digs, next x1.19 (119)"
        )
        assert await coins() == 400
        reply = await t.one("!mines 5")
        assert reply.startswith("safe! ") and "x1.19 = 119" in reply and "next x1.49 (149)" in reply
        reply = await t.one("!mines 5")
        assert reply.startswith("5 is dug already")
        assert await t.one("!mines 6") != ""
        assert await t.one("!mines cash") == "cashed x1.49: 149 coins (+49), bal 549"
        assert await t.one("!mines cash") == "mines: no game in play"

    async def test_boom(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[2, 9, 16]))
        t = Table()
        await t.one("!mines 100")
        await t.one("!mines 1")
        assert await t.one("!mines 9") == "BOOM, a mine at 9! Mines 2,9,16 | -100, bal 400"
        assert await coins() == 400

    async def test_cash_before_digging_gives_the_bet_back(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[1]))
        t = Table()
        await t.one("!mines 100 1")
        assert await t.one("!mines cash") == "mines: called off, 100 back, bal 500"

    async def test_all_safe_cells_cash_out(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[16]))
        t = Table()
        await t.one("!mines 10 1")
        for cell in range(1, 15):
            await t.one(f"!mines {cell}")
        assert await t.one("!mines 15") == "all safe cells dug! x15.52: 155 coins (+145), bal 645"

    async def test_dig_prompts_match_the_help(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[16]))
        t = Table()
        await t.one("!mines 10 1")
        reply = await t.one("!mines 1")
        assert reply.endswith("!mines <1-16> or cash"), reply
        for cell in range(2, 15):
            await t.one(f"!mines {cell}")
        # The longest field: 14 dug, a lead in front, the long radio name.
        reply = await t.one("!mines 14")
        assert reply.startswith("14 is dug already | ")
        assert "!mines <1-16>" in reply and "<cell" not in reply, reply

    async def test_bad_cell(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        t = Table()
        await t.one("!mines 10")
        for text in ("!mines 17", "!mines 0", "!mines 50 3", "!mines x"):
            assert await t.one(text) == "mines: finish this one first: !mines <1-16> or cash"

    async def test_expired_bets_come_back(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        rig_deck(monkeypatch, "10♠", "6♥", "9♣", "7♦")
        t = Table()
        await t.one("!mines 100")
        await t.one("!bj 50")
        assert await t.one("!bal") == "you have 350 coins, 150 in play"
        t.now += games.IDLE - 1
        assert await t.one("!bal") == "you have 350 coins, 150 in play"
        t.now += 1
        assert await t.one("!bal") == "you have 500 coins (150 back from an expired game)"
        assert await t.one("!bal") == "you have 500 coins"
        assert await t.one("!mines cash") == "mines: no game in play"

    async def test_playing_keeps_a_game_alive(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        t = Table()
        await t.one("!mines 100")
        t.now += games.IDLE - 60
        await t.one("!mines 5")
        t.now += games.IDLE - 60
        assert (await t.one("!mines cash")).startswith("cashed x1.19")

    async def test_a_dig_after_expiry_starts_no_wager(self, bot_db, monkeypatch):
        """Review: "!mines 7" on an expired field refunds it, never bets 7."""
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        t = Table()
        await t.one("!mines 100")
        t.now += games.IDLE
        assert await t.one("!mines 7") == (
            "mines: your field expired (100 back, bal 500); !mines <bet> starts a new one"
        )
        assert await coins() == 500
        assert await t.one("!mines cash") == "mines: no game in play"

    async def test_payouts_are_whole_coins_from_whole_numbers(self, bot_db, monkeypatch):
        """Review: 675 on 5 mines, all 11 safe cells, pays exactly 2,859,948."""
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3, 4, 5]))
        t = Table()
        await store.player_put("ch:ada", "Ada", 1000, {}, int(T0))
        await t.one("!mines 675 5")
        for cell in range(6, 16):
            await t.one(f"!mines {cell}")
        reply = await t.one("!mines 16")
        assert "2859948 coins" in reply
        assert await coins() == 1000 - 675 + 2_859_948

    def test_mines_pay(self):
        assert games.mines_pay(675, 5, 11) == 2_859_948
        assert games.mines_pay(10, 1, 15) == 155
        assert games.mines_pay(100, 3, 1) == 119
        assert games.mines_pay(10**9, 1, 15) == 15_520_000_000

    def test_multiplier_is_097_of_the_odds(self):
        assert games.mines_multiplier(3, 1) == pytest.approx(0.97 * 16 / 13)
        assert games.mines_multiplier(3, 2) == pytest.approx(0.97 * 16 / 13 * 15 / 12)
        assert games.mines_multiplier(1, 15) == pytest.approx(0.97 * 16)
        assert games.mines_multiplier(5, 0) == pytest.approx(0.97)


# --------------------------------------------------------------- roulette
class TestRoulette:
    async def test_bare_roulette_explains(self, bot_db):
        t = Table(radio="B")
        reply = await t.one("!roulette", "Al", ADA)
        assert "red, black, odd, even" in reply and "35:1" in reply
        await nobody_played()

    @pytest.mark.parametrize(
        ("pick", "spin", "reply"),
        [
            ("red", 1, "1 red | red: +100, bal 600"),
            ("red", 2, "2 black | red: -100, bal 400"),
            ("black", 2, "2 black | black: +100, bal 600"),
            ("odd", 3, "3 red | odd: +100, bal 600"),
            ("even", 3, "3 red | even: -100, bal 400"),
            ("low", 18, "18 red | low: +100, bal 600"),
            ("high", 19, "19 red | high: +100, bal 600"),
            ("high", 18, "18 red | high: -100, bal 400"),
            ("17", 17, "17 black | 17: +3500, bal 4000"),
            ("17", 18, "18 red | 17: -100, bal 400"),
            ("0", 0, "0 green | 0: +3500, bal 4000"),
            ("red", 0, "0 green | red: -100, bal 400"),
            ("even", 0, "0 green | even: -100, bal 400"),
        ],
    )
    async def test_payouts(self, bot_db, monkeypatch, pick, spin, reply):
        monkeypatch.setattr(games, "rng", Rig(randrange=spin))
        t = Table()
        assert await t.one(f"!roulette 100 {pick}") == reply

    async def test_pick_first_works(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randrange=1))
        t = Table()
        assert await t.one("!roulette red 100") == "1 red | red: +100, bal 600"

    async def test_a_bet_that_could_pass_the_cap_is_refused(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randrange=0))
        t = Table()
        start = games.MAX_COINS // 10
        await store.player_put("ch:ada", "Ada", start, {}, int(T0))
        reply = await t.one("!roulette all 0")
        assert "the most anyone can hold is 1,000,000,000,000 coins; bet less" in reply
        assert await coins() == start
        assert await t.one("!roulette 100 0") == f"0 green | 0: +3500, bal {start + 3500}"

    def test_credit_stops_at_the_cap(self):
        p = games.Player("ch:ada", "Ada", games.MAX_COINS - 5, {})
        p.credit(100)
        assert p.coins == games.MAX_COINS

    def test_wheel(self):
        assert len(games.RED) == 18
        black = [n for n in range(1, 37) if n not in games.RED]
        assert len(black) == 18
        assert all(games.roulette_payout(str(n), n) == 36 for n in range(37))


# --------------------------------------------------------------- russian roulette
class TestRussianRoulette:
    @pytest.mark.parametrize(
        ("bullets", "mult", "win"),
        [(1, "1.10", 110), (2, "1.25", 125), (3, "2.00", 200), (4, "4.00", 400), (5, "6.00", 600)],
    )
    async def test_live_pays_the_multiplier(self, bot_db, monkeypatch, bullets, mult, win):
        monkeypatch.setattr(games, "rng", Rig(randrange=5))  # the empty chamber
        t = Table()
        assert await t.one(f"!rr 100 {bullets}") == (
            f"click. {bullets} of 6 loaded, you live: x{mult} = {win} (+{win - 100}), "
            f"bal {400 + win}"
        )

    @pytest.mark.parametrize("bullets", [1, 2, 3, 4, 5])
    async def test_bang_loses_the_bet(self, bot_db, monkeypatch, bullets):
        monkeypatch.setattr(games, "rng", Rig(randrange=bullets - 1))
        t = Table()
        assert await t.one(f"!rr 100 {bullets}") == f"BANG. {bullets} of 6 loaded: -100, bal 400"

    async def test_one_bullet_by_default(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randrange=1))
        t = Table()
        assert (await t.one("!rr 100")).startswith("click. 1 of 6 loaded")

    def test_multipliers(self):
        assert games.RR_PERCENT == {1: 110, 2: 125, 3: 200, 4: 400, 5: 600}


# --------------------------------------------------------------- tic-tac-toe
class TestTicTacToe:
    async def test_win_pays_50(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig())
        t = Table()
        assert await t.one("!ttt") == "1 2 3|4 5 6|7 8 9 | you are X: !ttt <1-9>"
        assert await t.one("!ttt 1") == "X 2 3|4 O 6|7 8 9 | I took 5, your move"
        assert await t.one("!ttt 9") == "X 2 O|4 O 6|7 8 X | I took 3, your move"
        assert await t.one("!ttt 7") == "X 2 O|O O 6|X 8 X | I took 4, your move"
        assert await t.one("!ttt 8") == "X 2 O|O O 6|X X X | you win! +50, bal 550"
        assert await coins() == 550

    async def test_draw_pays_10(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig())
        t = Table()
        await t.one("!ttt 5")  # O takes the corner 1
        await t.one("!ttt 9")  # nothing to win or block: the corner 3
        await t.one("!ttt 2")  # O blocks 8
        await t.one("!ttt 4")  # O blocks 6
        assert await t.one("!ttt 7") == "O X O|X X O|X O X | draw, +10, bal 510"

    async def test_bot_wins(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig())
        t = Table()
        await t.one("!ttt 2")
        await t.one("!ttt 3")
        assert await t.one("!ttt 6") == "O X X|4 O X|7 8 O | I took 9 and win"
        assert await coins() == 500

    async def test_taken_cells_and_bad_cells(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig())
        t = Table()
        await t.one("!ttt 1")
        assert await t.one("!ttt 1") == "X 2 3|4 O 6|7 8 9 | 1 is taken, pick a free cell"
        assert await t.one("!ttt 5") == "X 2 3|4 O 6|7 8 9 | 5 is taken, pick a free cell"
        assert await t.one("!ttt 10") == "X 2 3|4 O 6|7 8 9 | pick a cell 1-9"
        assert await t.one("!ttt new") == "1 2 3|4 5 6|7 8 9 | you are X: !ttt <1-9>"

    def test_bot_never_plays_a_taken_cell(self):
        r = random.Random(11)
        for _ in range(3000):
            b = "." * 9
            mark = "X"
            while games.ttt_winner(b) is None and "." in b:
                if mark == "X":
                    i = r.choice([j for j, c in enumerate(b) if c == "."])
                else:
                    i = games.ttt_move(b, r)
                    assert b[i] == "."
                b = b[:i] + mark + b[i + 1 :]
                mark = "O" if mark == "X" else "X"

    def test_bot_is_decent_not_perfect(self):
        # It wins when it can and blocks when it must.
        assert games.ttt_move("OO.XX....", random.Random(1)) == 2
        assert games.ttt_move("XX..O....", random.Random(1)) == 2
        # Corners 1 and 9 against the center: perfect play takes an edge; the
        # bot takes a corner, which loses to a double threat (see test_win_pays_50).
        assert games.ttt_move("X...O...X", random.Random(1)) in (2, 6)


# --------------------------------------------------------------- help and quiet
class TestHelpAndQuiet:
    async def test_help_lists_games_only_when_on(self, bot_db):
        off = Table(games_on=False)
        _, replies = await off.say("help")
        assert replies and not any("!bj" in r for r in replies)
        _, replies = await off.say("help games")
        assert not any(r.startswith("games: !bj") for r in replies)

        _, replies = await off.say("help")
        assert len(replies) == 1 and "!games" not in replies[0]

        on = Table()
        _, replies = await on.say("help")
        # one message: the list, then a pointer to the games
        assert len(replies) == 1 and " | !games | help <cmd> for more" in replies[0]
        assert "!bj" not in replies[0]
        _, replies = await on.say("help games")
        assert len(replies) == 1 and replies[0].startswith("games: !bj")
        _, replies = await on.say("help bj")
        assert len(replies) == 1 and "3:2" in replies[0]

    async def test_help_messages_each_fit_one_message(self, bot_db):
        t = Table()
        room = t.eng._room(chan("x", EMOJI_NAME, ADA))
        _, replies = await t.say("help", EMOJI_NAME, ADA)
        assert len(replies) == 1 and blen(replies[0]) <= room

    @pytest.mark.parametrize("private", [False, True])
    async def test_help_for_each_game_fits_135(self, bot_db, private):
        """Review: help roulette/mines were 137/139 characters by DM."""
        t = Table()
        sender = EMOJI_NAME if not private else "Ada"
        room = min(135, t.eng._room(chan("x", sender, ADA)) if not private else 135)
        for name in ("games", "bj", "mines", "roulette", "rr", "ttt", "work", "crime", "top"):
            reply = await t.one(f"help {name}", sender, ADA, private=private)
            assert len(reply) <= 135 and blen(reply) <= room, (name, reply)
            assert not reply.endswith(" ..."), reply

    async def test_dm_help_with_a_long_intro_fits_135(self, bot_db):
        t = Table(onboarding={"text": "x" * 55})
        _, replies = await t.say("help", "Ada", ADA, private=True)
        assert len(replies) == 1 and len(replies[0]) <= 135, replies

    async def test_help_for_an_off_game_says_so_first(self, bot_db):
        t = Table(games_on=False)
        reply = await t.one("help mines")
        assert reply == (
            "!mines <bet> [1-5] (off) - 4x4 minefield, 1-5 mines (default 3):"
            " !mines <1-16> digs, !mines cash cashes out"
        )

    async def test_no_sender_name_no_game(self, bot_db):
        """Review: an unresolved sender ("name [x]: text" not split) plays nothing."""
        t = Table()
        for text in ("!work [Mobile]: hello", "!bal", "!top"):
            out, replies = await t.say(text, None, None)
            assert replies == [] and (out is None or out.decision != policy.REPLIED), text
        await nobody_played()

    async def test_argument_free_commands_take_no_words(self, bot_db):
        t = Table()
        for text in ("!work hard", "!top of the hill", "!bal ance", "!crime pays", "!games night"):
            out, replies = await t.say(text)
            assert replies == [] and (out is None or out.decision != policy.REPLIED), text
        await nobody_played()

    async def test_a_game_switched_off_before_sending_keeps_the_coins(self, bot_db, monkeypatch):
        """Review: a bet is saved only when its reply goes out."""
        monkeypatch.setattr(games, "rng", Rig(randrange=0))  # red loses
        t = Table()
        await t.one("!bal")
        await t.eng._send_lock.acquire()
        task = asyncio.create_task(t.say("!roulette 100 red"))
        for _ in range(20):
            await asyncio.sleep(0)
        t.eng.settings = on_settings(commands={}, limits=NO_GAPS)
        t.eng._send_lock.release()
        out, replies = await task
        assert out is not None and out.decision == policy.DISABLED and replies == []
        assert await coins() == 500
        t.eng.settings = on_settings(commands={"games": True}, limits=NO_GAPS)
        assert await t.one("!bal") == "you have 500 coins"  # the games lock was let go

    async def test_a_send_refused_by_the_radio_undoes_the_bet(self, bot_db, monkeypatch):
        from app.othex.bot.engine import SendBlocked

        monkeypatch.setattr(games, "rng", Rig(randrange=0))
        t = Table()
        await t.one("!bal")
        send = t.eng.send

        async def refuse(ctx, text):
            raise SendBlocked(policy.DISABLED, "radio refused")

        t.eng.send = refuse
        out, _ = await t.say("!roulette 100 red")
        assert out is not None and out.decision == policy.DISABLED
        assert await coins() == 500
        t.eng.send = send
        await t.say("!roulette 100 red", "Cy", None)
        t.eng.send = refuse
        await t.say("!work", "Di", None)
        assert await store.player_get("ch:di") is None  # a new player's row is removed
        t.eng.send = send
        assert await coins("ch:cy") == 400

    async def test_switched_off_while_the_reply_waits_for_the_radio(self, bot_db, monkeypatch):
        """The bet counts when the reply still goes out, and only then."""
        from app.othex.bot.engine import SendBlocked

        monkeypatch.setattr(games, "rng", Rig(randrange=0))  # red loses
        t = Table()
        await t.one("!bal")
        for goes_out, left in ((False, 500), (True, 400)):
            waiting, radio_free = asyncio.Event(), asyncio.Event()

            async def send(_ctx, _text, ok=goes_out, at=waiting, free=radio_free):
                at.set()
                await free.wait()
                if not ok:
                    raise SendBlocked(policy.DISABLED, "turned off before sending")

            t.eng.send = send
            task = asyncio.create_task(t.eng.process(chan("!roulette 100 red", "Ada", ADA)))
            await asyncio.wait_for(waiting.wait(), 5)
            task.cancel()
            await asyncio.sleep(0.01)
            radio_free.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert await coins() == left

    async def test_a_radio_that_is_not_connected_costs_no_coins(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randrange=0))  # red loses
        t = Table()
        await t.one("!bal")
        t.eng.send = t.eng._core_send
        out, _ = await t.say("!roulette 100 red")
        assert out is not None and out.decision != policy.REPLIED
        assert await coins() == 500

    @pytest.mark.parametrize("during", ["save", "undo"])
    async def test_switched_off_while_the_coins_are_written(self, bot_db, monkeypatch, during):
        """Saved or given back as a whole, also when it is switched off once more meanwhile."""
        from app.othex.bot.engine import SendBlocked

        monkeypatch.setattr(games, "rng", Rig(randrange=0))  # red loses
        t = Table()
        await t.one("!bal")
        put, writing, go_on, sends = store.player_put, asyncio.Event(), asyncio.Event(), []
        writes = []

        async def slow_put(*args):
            writes.append(args)
            slow = len(writes) == (1 if during == "save" else 2)
            if slow and during == "undo":
                writing.set()
                await go_on.wait()
            await put(*args)
            if slow and during == "save":
                writing.set()
                await go_on.wait()

        async def refuse(_ctx, _text):
            sends.append(_text)
            raise SendBlocked(policy.DISABLED, "turned off before sending")

        monkeypatch.setattr(store, "player_put", slow_put)
        t.eng.send = refuse
        task = asyncio.create_task(t.eng.process(chan("!roulette 100 red", "Ada", ADA)))
        await asyncio.wait_for(writing.wait(), 5)
        for _ in range(2):
            task.cancel()
            await asyncio.sleep(0.01)
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert len(sends) == (0 if during == "save" else 1)
        assert await coins() == 500
        assert not t.eng.games_lock.locked()

    async def test_nothing_is_sent_unprompted(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(sample=[1, 2, 3]))
        rig_deck(monkeypatch, "10♠", "6♥", "9♣", "7♦")
        t = Table()
        await t.one("!mines 100")
        await t.one("!bj 100")
        await t.one("!ttt 1")
        count = len(t.sent)
        t.now += games.IDLE * 4
        t.clock.t += games.IDLE * 4
        for _ in range(5):
            await asyncio.sleep(0)
        assert len(t.sent) == count
        # The bets stay held until Ada speaks again, then come back.
        assert await coins() == 300
        assert await t.one("!bal") == "you have 500 coins (200 back from an expired game)"

    async def test_test_console_saves_nothing(self, bot_db, monkeypatch):
        from app.othex.bot import router as bot_router

        t = Table()
        monkeypatch.setattr(bot_router, "engine", t.eng)
        monkeypatch.setattr(games, "rng", Rig(randint=99))
        res = await bot_router.test_console(
            bot_router.TestRequest(text="!work", sender="Ada", sender_key=ADA, channel="")
        )
        assert res["parts"][0]["text"] == "bot: work paid 99 coins; you have 599"
        assert t.sent == []
        await nobody_played()

    async def test_one_player_at_a_time(self, bot_db, monkeypatch):
        monkeypatch.setattr(games, "rng", Rig(randrange=2))
        t = Table()
        await t.one("!bal")
        outs = await asyncio.gather(
            *(t.eng.process(chan("!roulette 300 red", "Ada", ADA)) for _ in range(3))
        )
        assert all(o is not None for o in outs)
        # One bet of 300 is lost; the other two find only 200 coins left.
        assert await coins() == 200

"""Runs without the internet: python3 -m unittest"""
import io
import json
import logging
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path

from faucet import chain, names
from faucet.config import Config, load
from faucet.service import Faucet, Refused
from faucet.store import Store
from faucet.web import create_app, visitor_address
from tools.build_words import AVOID, distance

KEY = "BTS6MRyAjQq8ud7hVNYcfnVPJqcVpscN5So8BhtHuGYqET5GDW5CV"
OTHER = chain.public_key_text(bytes.fromhex("02c6047f9441ed7d6d3045406e95c07cd85c778e4b8cef3ca7abac09b95c709ee5"))
NOW = 1_800_000_000
logging.getLogger("faucet").addHandler(logging.NullHandler())
logging.getLogger("faucet").propagate = False


class FakeChain:
    """Stands in for a BitShares node. `sent` holds every transaction the faucet tried to send."""

    chain_id = chain.MAINNET

    def __init__(self):
        self.accounts = {"payer": {"id": "1.2.100", "name": "payer", "lifetime_referrer": "1.2.100"}}
        self.sent, self.cost, self.time, self.reply, self.accepts = [], 489819, NOW, None, True

    def account(self, name):
        return self.accounts.get(name)

    def name_starts(self, prefix):
        return any(name.startswith(prefix) for name in self.accounts)

    def fee(self, op):
        return self.cost

    def head(self):
        return {"head_block_number": 117425750, "head_block_id": "06ffc85600112233445566778899aabbccddeeff",
                "time": datetime.fromtimestamp(self.time, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")}

    def broadcast(self, tx):
        self.sent.append(tx)
        [[_, op]] = tx["operations"]
        if self.accepts:
            self.accounts[op["name"]] = {"id": "1.2.200", "name": op["name"], "owner": op["owner"]}
        if self.reply:
            raise self.reply


class FakeSigner:
    public_key = KEY

    def sign(self, chain_id, data):
        return "1f" + "11" * 64


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.node = Path(folder.name), FakeChain()

    def faucet(self, mode="live", **settings):
        base = {"accounts_in_total": 100, "accounts_per_network_per_day": 100, "offers_per_network_per_hour": 1000,
                "key_file": "x", "wallet_origins": ("https://wallet.example",), "trusted_proxies": ("127.0.0.1",)}
        config = Config(registrar="payer", nodes=["x"], mode=mode, **{**base, **settings})

        def sleep(seconds):
            self.node.time += seconds

        return Faucet(config, self.node, Store(self.folder / "t.db"), FakeSigner(), lambda: self.now, sleep)

    now = NOW

    @staticmethod
    def request(offer, name=None, **changes):
        return {"name": name or offer["names"][0], "owner_key": KEY, "active_key": KEY, "memo_key": KEY,
                "offer": offer["offer"], **changes}

    def refused(self, status, action, *values):
        with self.assertRaises(Refused) as caught:
            action(*values)
        self.assertEqual(caught.exception.status, status, caught.exception)
        return str(caught.exception)


class Names(Case):
    def test_words_are_easy_to_tell_apart(self):
        for words in (names.FIRST, names.SECOND):
            self.assertGreater(len(words), 100)
            for i, word in enumerate(words):
                self.assertRegex(word, r"^[a-z]{4,9}$")
                self.assertNotIn(word, AVOID)
                self.assertTrue(all(distance(word, other) > 1 for other in words[:i]), word)
        self.assertFalse(set(names.FIRST) & set(names.SECOND))

    def test_every_name_is_cheap_and_recognised(self):
        for _ in range(3000):
            name = names.random_name()
            self.assertTrue(names.is_basic_fee(name))
            self.assertEqual(names.word_pair(name), name.rsplit("-", 1)[0])

    def test_other_names_are_not_recognised(self):
        for name in ("maple-river", "maple-river-4", "maple-river-420", "maple-river-10", "Maple-river-42", "maple-river-42\n",
                     "river-maple-42", "binance-river-42", "maple--river-42", "maple-river-42.x", ""):
            self.assertIsNone(names.word_pair(name), name)

    def test_offers_cannot_be_forged_or_kept(self):
        offer = names.make_offer(b"s" * 32, ["maple-river-42"], NOW + 60)
        self.assertEqual(names.read_offer(b"s" * 32, offer, NOW)["names"], ["maple-river-42"])
        self.assertIsNone(names.read_offer(b"s" * 32, offer, NOW + 60))
        self.assertIsNone(names.read_offer(b"t" * 32, offer, NOW))
        body, seal = offer.split(".")
        changed = names._b64(names._unb64(body).replace(b"maple", b"lemon"))
        for bad in (f"{changed}.{seal}", body, "", "a.b.c", "é.é", None, 5, [offer]):
            self.assertIsNone(names.read_offer(b"s" * 32, bad, NOW), bad)


class Keys(Case):
    def test_public_keys(self):
        self.assertEqual(chain.public_key_text(chain.public_key_bytes(KEY)), KEY)
        off_curve = chain.public_key_text(b"\x02" + (5).to_bytes(32, "big"))
        # Graphene's published developer test key, not a secret: private keys must be refused here
        private = "5KQwrPbwdL6PhXujxW37FSSQZ1JiwsST4cqQzDeyXtP79zkvFD3"
        for bad in (KEY[:-1] + "W", KEY[3:], "BTS", "", None, 7, off_curve, "TEST" + KEY[3:], private, KEY + "0" * 5000):
            with self.assertRaises(ValueError):
                chain.public_key_bytes(bad)


class Register(Case):
    def test_creates_the_account_the_visitor_asked_for(self):
        faucet = self.faucet()
        offer = faucet.offer("203.0.113.5")
        self.assertEqual(len(set(offer["names"])), 3)
        result = faucet.register(self.request(offer, offer["names"][1], active_key=OTHER), "203.0.113.5")
        self.assertEqual(result["account"]["name"], offer["names"][1])
        [[[_, op]]] = [tx["operations"] for tx in self.node.sent]
        self.assertEqual((op["name"], op["registrar"], op["referrer"]), (offer["names"][1], "1.2.100", "1.2.100"))
        self.assertEqual((op["owner"]["key_auths"], op["active"]["key_auths"]), ([[KEY, 1]], [[OTHER, 1]]))
        self.assertEqual(op["options"]["voting_account"], "1.2.5")
        self.assertEqual(faucet.store.summary(), {"created": {"accounts": 1, "fees": 489819}})

    def test_only_offered_names(self):
        faucet = self.faucet()
        offer, another = faucet.offer("a"), faucet.offer("a")
        for request in (self.request(offer, another["names"][0]), {**self.request(offer), "offer": None},
                        self.request(offer, "binance-support-24"), self.request(offer, name="payer2"),
                        self.request(offer, name=["x"]), self.request(offer, owner_key="nonsense"),
                        {"name": offer["names"][0]}, None, [], "x"):
            self.refused(400, faucet.register, request, "a")
        self.now += 31 * 60
        self.refused(400, faucet.register, self.request(offer), "a")
        self.assertEqual(self.node.sent, [])

    def test_one_account_for_each_offer_and_word_pair(self):
        faucet = self.faucet()
        offer = faucet.offer("a")
        faucet.register(self.request(offer), "a")
        self.assertIn("already been used", self.refused(429, faucet.register, self.request(offer, offer["names"][1]), "a"))
        pair = names.word_pair(offer["names"][0])
        twin = {"names": [pair + "-77"], "offer": names.make_offer(faucet.store.secret, [pair + "-77"], NOW + 60)}
        self.refused(409, faucet.register, self.request(twin), "a")
        self.assertEqual(len(self.node.sent), 1)

    def test_limits(self):
        faucet = self.faucet(accounts_per_network_per_day=1, accounts_per_day=2, accounts_in_total=3)

        def go(address):
            return faucet.register(self.request(faucet.offer(address)), address)

        go("2001:db8:1:1::1")
        self.assertIn("Your network", self.refused(429, go, "2001:db8:1:1:ffff::9"))  # same /64
        go("203.0.113.5")
        self.assertIn("Today's", self.refused(429, go, "203.0.113.6"))
        self.now += 86400
        self.node.time += 86400
        go("203.0.113.5")
        self.assertIn("all of its", self.refused(429, go, "203.0.113.6"))
        self.assertEqual(len(self.node.sent), 3)

    def test_limits_hold_when_everyone_asks_at_once(self):
        faucet = self.faucet(accounts_in_total=5)
        requests, results = [self.request(faucet.offer(str(i))) for i in range(24)], []

        def go(request):
            try:
                results.append(bool(faucet.register(request, "a")["account"]))
            except Refused:
                results.append(False)

        threads = [threading.Thread(target=go, args=[request]) for request in requests]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual((len(results), sum(results), len(self.node.sent)), (24, 5, 5))

    def test_offer_limit(self):
        faucet = self.faucet(offers_per_network_per_hour=2)
        faucet.offer("203.0.113.5"), faucet.offer("203.0.113.5"), faucet.offer("203.0.113.6")
        self.refused(429, faucet.offer, "203.0.113.5")
        self.now += 3600
        faucet.offer("203.0.113.5")

    def test_never_pays_more_than_max_fee(self):
        faucet = self.faucet()
        self.node.cost = 10 * 100_000 + 1
        self.refused(503, faucet.register, self.request(faucet.offer("a")), "a")
        self.assertEqual((self.node.sent, faucet.store.summary()), ([], {}))

    def test_preview_sends_and_records_nothing(self):
        faucet = self.faucet(mode="preview")
        result = faucet.register(self.request(faucet.offer("a")), "a")
        self.assertIn("no account was created", result["error"]["base"][0])
        self.assertEqual(result["preview"]["transaction"]["signatures"], [])
        self.assertEqual((self.node.sent, faucet.store.summary()), ([], {}))


class WhatHappened(Case):
    """The faucet must never say an account failed when it exists, or keep a place that wasn't used."""

    def go(self):
        faucet = self.faucet()
        try:
            return faucet, faucet.register(self.request(faucet.offer("a")), "a")
        except Refused as refused:
            return faucet, refused.status

    def test_refused(self):
        self.node.reply, self.node.accepts = chain.NodeRefused("no"), False
        faucet, result = self.go()
        self.assertEqual((result, faucet.store.summary()), (502, {}))

    def test_no_reply_but_it_went_through(self):
        self.node.reply = chain.ChainError("timed out")
        faucet, result = self.go()
        self.assertIn("account", result)
        self.assertEqual(faucet.store.summary()["created"]["accounts"], 1)

    def test_no_reply_and_it_never_arrives(self):
        self.node.reply, self.node.accepts = chain.ChainError("timed out"), False
        faucet, result = self.go()
        self.assertEqual((result, faucet.store.summary()), (502, {}))
        self.assertGreater(self.node.time, NOW + 36)  # waited until it had certainly run out

    def test_network_lost_after_sending(self):
        self.node.reply = chain.ChainError("timed out")
        real = self.node.account
        self.node.account = lambda name: real(name) if name == "payer" else self.fail_to_answer()
        faucet, result = self.go()
        self.assertEqual((result, faucet.store.summary()["unknown"]["accounts"]), (504, 1))

    def test_hanging_nodes_do_not_keep_the_visitor_waiting(self):
        faucet = self.faucet()
        request = self.request(faucet.offer("a"))

        def pass_time(seconds):
            self.now += seconds

        def hang(*_):
            pass_time(16)  # two nodes, eight seconds each
            raise chain.ChainError("timed out")

        def send_then_hang(tx):
            self.node.head = self.node.account = hang
            hang()

        self.node.broadcast, faucet.sleep = send_then_hang, pass_time
        self.assertIn("may have been created", self.refused(504, faucet.register, request, "a"))
        self.assertLessEqual(self.now - NOW, 90)
        self.assertEqual(faucet.store.summary()["unknown"]["accounts"], 1)

    @staticmethod
    def fail_to_answer():
        raise chain.ChainError("offline")

    def test_quiet_node_then_a_refusal_is_not_a_no(self):
        node = chain.Node(["https://one", "https://two"])
        node.checked = {"https://one", "https://two"}

        def post(url, *_):
            if url == "https://one":
                raise TimeoutError
            return {"error": {"message": "duplicate transaction"}}

        node._post = post
        with self.assertRaises(chain.ChainError) as caught:
            node.broadcast({})
        self.assertNotIsInstance(caught.exception, chain.NodeRefused)
        node.urls = ["https://two"]
        self.assertRaises(chain.NodeRefused, node.broadcast, {})

    def test_node_on_another_chain_is_skipped(self):
        node = chain.Node(["https://one"])
        node._post = lambda *_: {"result": "another"}
        self.assertRaises(chain.ChainError, node.account, "x")


class Check(Case):
    """The operator's check gives reasons, never a traceback."""

    def setUp(self):
        super().setUp()
        self.node.accounts["payer"]["active"] = {"weight_threshold": 1, "key_auths": [[KEY, 1]]}
        self.node.balance = lambda account: 10**9
        self.node.hex_of = lambda tx: chain.serialize(tx).hex()

    def test_all_well(self):
        facts, problems = self.faucet().check()
        self.assertEqual((facts["registrar"], facts["fee"], problems), ("payer", "4.89819 BTS", []))

    def test_no_node_answers(self):
        self.node.account = lambda name: WhatHappened.fail_to_answer()
        self.assertEqual(self.faucet().check(), ({}, ["the check could not finish: offline"]))

    def test_registrar_does_not_exist(self):
        del self.node.accounts["payer"]
        [problem] = self.faucet().check()[1]
        self.assertIn("does not exist", problem)

    def test_keeps_what_it_found_before_it_had_to_stop(self):
        self.node.accounts["payer"]["lifetime_referrer"] = "1.2.3"
        self.node.cost = 10 * 100_000 + 1
        member, *_, fee = self.faucet().check()[1]
        self.assertIn("not a lifetime member", member)
        self.assertIn("costs more", fee)


class Web(Case):
    def call(self, app, method, path, body=None, **environ):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        seen = {}

        def start(status, headers):
            seen.update(status=int(status[:3]), headers=dict(headers))

        out = b"".join(app({"REQUEST_METHOD": method, "PATH_INFO": path, "CONTENT_TYPE": "application/json",
                            "CONTENT_LENGTH": str(len(data)), "wsgi.input": io.BytesIO(data),
                            "REMOTE_ADDR": "127.0.0.1", **environ}, start))
        return seen["status"], json.loads(out) if out else None, seen["headers"]

    def test_the_two_steps(self):
        app = create_app(self.faucet())
        status, offer, headers = self.call(app, "POST", "/api/v1/names", HTTP_ORIGIN="https://wallet.example")
        self.assertEqual((status, headers["Access-Control-Allow-Origin"]), (200, "https://wallet.example"))
        body = {"account": {**self.request(offer), "refcode": None, "referrer": None}}  # what the wallet sends
        status, result, _ = self.call(app, "POST", "/api/v1/accounts", body)
        self.assertEqual((status, result["account"]["name"]), (201, offer["names"][0]))

    def test_everything_else(self):
        app = create_app(self.faucet())
        for status, *request in ((404, "GET", "/x"), (405, "GET", "/api/v1/names"), (400, "POST", "/api/v1/accounts", b"{"),
                                 (400, "POST", "/api/v1/accounts", []), (400, "POST", "/api/v1/accounts", b"[" * 8000),
                                 (413, "POST", "/api/v1/accounts", b" " * 9000), (200, "GET", "/")):
            self.assertEqual(self.call(app, *request)[0], status, request[:2])
        self.assertEqual(self.call(app, "POST", "/api/v1/accounts", {}, CONTENT_TYPE="text/plain")[0], 415)
        status, body, headers = self.call(app, "OPTIONS", "/api/v1/names", HTTP_ORIGIN="https://evil.example")
        self.assertEqual((status, body), (204, None))
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_an_unreachable_network_is_reported_plainly(self):
        app = create_app(self.faucet())
        self.node.name_starts = lambda prefix: WhatHappened.fail_to_answer()
        status, body, _ = self.call(app, "POST", "/api/v1/names")
        self.assertEqual(status, 503)
        self.assertNotIn("offline", body["error"]["base"][0])

    def test_visitors_cannot_fake_their_address(self):
        def address(remote, forwarded):
            return visitor_address({"REMOTE_ADDR": remote, "HTTP_X_FORWARDED_FOR": forwarded}, ["127.0.0.1"])

        self.assertEqual(address("127.0.0.1", "1.1.1.1, 203.0.113.5"), "203.0.113.5")
        self.assertEqual(address("203.0.113.5", "1.1.1.1"), "203.0.113.5")
        self.assertEqual(address("127.0.0.1", ""), "127.0.0.1")


class Settings(Case):
    def test_mistakes_stop_the_faucet(self):
        example = (Path(__file__).parent.parent / "config.example.toml").read_text()
        path = self.folder / "config.toml"
        path.write_text(example)
        config = load(path)
        self.assertEqual((config.mode, config.accounts_in_total), ("preview", 1))
        for wrong in (example + "\nmaxfee = 1", example.replace('"preview"\n', '"Live"\n'), example.replace('"preview"\n', '"live"\n'),
                      example.replace("max_fee = 10 ", "max_fee = -1 "), example.replace("accounts_per_day = 25", 'accounts_per_day = "25"')):
            path.write_text(wrong)
            self.assertRaises(ValueError, load, path)


if __name__ == "__main__":
    unittest.main()

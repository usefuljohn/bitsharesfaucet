"""Runs without the internet: python3 -m unittest"""

import io
import json
import logging
import tempfile
import threading
import unittest
from datetime import UTC, datetime
from pathlib import Path

from faucet import chain, names
from faucet.config import Config, load
from faucet.service import Faucet, Refused
from faucet.store import Store
from faucet.web import create_app, visitor_address

KEY = "BTS6MRyAjQq8ud7hVNYcfnVPJqcVpscN5So8BhtHuGYqET5GDW5CV"
OTHER = chain.public_key_text(
    bytes.fromhex("02c6047f9441ed7d6d3045406e95c07cd85c778e4b8cef3ca7abac09b95c709ee5")
)
NOW = 1_800_000_000
logging.getLogger("faucet").addHandler(logging.NullHandler())
logging.getLogger("faucet").propagate = False


class FakeChain:
    """Stands in for a BitShares node. `sent` holds every transaction the faucet tried to send."""

    chain_id = chain.MAINNET

    def __init__(self):
        self.accounts = {
            "payer": {"id": "1.2.100", "name": "payer", "lifetime_referrer": "1.2.100"}
        }
        self.sent, self.cost, self.time, self.reply, self.accepts = (
            [],
            489819,
            NOW,
            None,
            True,
        )

    def account(self, name):
        return self.accounts.get(name)

    def name_starts(self, prefix):
        return any(name.startswith(prefix) for name in self.accounts)

    def fee(self, op):
        return self.cost

    def head(self):
        return {
            "head_block_number": 117425750,
            "head_block_id": "06ffc85600112233445566778899aabbccddeeff",
            "time": datetime.fromtimestamp(self.time, UTC).strftime(
                "%Y-%m-%dT%H:%M:%S"
            ),
        }

    def broadcast(self, tx):
        self.sent.append(tx)
        [[_, op]] = tx["operations"]
        if self.accepts:
            self.accounts[op["name"]] = {
                "id": "1.2.200",
                "name": op["name"],
                "owner": op["owner"],
            }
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
        base = {
            "accounts_in_total": 100,
            "accounts_per_network_per_day": 100,
            "offers_per_network_per_hour": 1000,
            "key_file": "x",
            "wallet_origins": ("https://wallet.example",),
            "trusted_proxies": ("127.0.0.1",),
        }
        config = Config(
            registrar="payer", nodes=["x"], mode=mode, **{**base, **settings}
        )

        def sleep(seconds):
            self.node.time += seconds

        return Faucet(
            config,
            self.node,
            Store(self.folder / "t.db"),
            FakeSigner(),
            lambda: self.now,
            sleep,
        )

    now = NOW

    @staticmethod
    def request(offer, name=None, **changes):
        return {
            "name": name or offer["names"][0],
            "owner_key": KEY,
            "active_key": KEY,
            "memo_key": KEY,
            "offer": offer["offer"],
            **changes,
        }

    def refused(self, status, action, *values):
        with self.assertRaises(Refused) as caught:
            action(*values)
        self.assertEqual(caught.exception.status, status, caught.exception)
        return str(caught.exception)


class Names(Case):
    def test_random_scheme_names_are_easy_to_tell_apart(self):
        for _ in range(100):
            name1 = names.random_name_for_scheme("random")
            name2 = names.random_name_for_scheme("random")
            self.assertNotEqual(name1, name2)
            self.assertRegex(name1, r"^[a-z][a-z0-9]{23}$")
            self.assertTrue(names.is_basic_fee(name1))
            self.assertEqual(names.word_pair_for_scheme(name1, "random"), name1)
            self.assertFalse(name1.startswith("-"))
            self.assertFalse(name1.endswith("-"))
            self.assertNotIn("-", name1)

    def test_wordlist_scheme_names_are_valid(self):
        for _ in range(100):
            name = names.random_name_for_scheme("wordlist")
            self.assertRegex(name, r"^[a-z]+-[a-z]+-[2-9]{2}$")
            self.assertTrue(names.is_basic_fee(name))
            pair = names.word_pair_for_scheme(name, "wordlist")
            self.assertIsNotNone(pair)
            self.assertRegex(pair, r"^[a-z]+-[a-z]+$")

    def test_invalid_names_are_not_recognised_random_scheme(self):
        for name in (
            "ab",  # too short
            "ab" * 13,  # too long
            "1abc" + "x" * 20,  # starts with digit
            "-abc" + "x" * 20,  # starts with dash
            "abc" + "x" * 20 + "-",  # ends with dash
            "abc.." + "x" * 18,  # consecutive dots
            "abc123",  # no digit, no dash, has vowels
            "ABCabc123",  # uppercase
            "maple-river",  # wordlist format
            "maple-river-42",  # wordlist format
            "",  # empty
        ):
            self.assertIsNone(names.word_pair_for_scheme(name, "random"), name)

    def test_invalid_names_are_not_recognised_wordlist_scheme(self):
        for name in (
            "maple-river",  # missing number
            "maple-river-4",  # too short number
            "maple-river-420",  # too long number
            "maple-river-10",  # contains 0,1
            "Maple-river-42",  # uppercase
            "maple-river-42\n",  # newline
            "maple-river-42.x",  # dot
            "maple--river-42",  # double dash
            "v4g0w5fqojx1b25t2p3mnr6h",  # random format
            "unknown-word-42",  # unknown words
            "",  # empty
        ):
            self.assertIsNone(names.word_pair_for_scheme(name, "wordlist"), name)

    def test_offers_cannot_be_forged_or_kept(self):
        offer = names.make_offer(b"s" * 32, ["qwertyuiopasdfghjklzxcvbnm12"], NOW + 60)
        self.assertEqual(
            names.read_offer(b"s" * 32, offer, NOW)["names"],
            ["qwertyuiopasdfghjklzxcvbnm12"],
        )
        self.assertIsNone(names.read_offer(b"s" * 32, offer, NOW + 60))
        self.assertIsNone(names.read_offer(b"t" * 32, offer, NOW))
        body, seal = offer.split(".")
        changed = names._b64(names._unb64(body).replace(b"qwerty", b"zxcvbn"))
        for bad in (f"{changed}.{seal}", body, "", "a.b.c", "é.é", None, 5, [offer]):
            self.assertIsNone(names.read_offer(b"s" * 32, bad, NOW), bad)


class Keys(Case):
    def test_public_keys(self):
        self.assertEqual(chain.public_key_text(chain.public_key_bytes(KEY)), KEY)
        off_curve = chain.public_key_text(b"\x02" + (5).to_bytes(32, "big"))
        # Graphene's published developer test key, not a secret: private keys must be refused here
        private = "5KQwrPbwdL6PhXujxW37FSSQZ1JiwsST4cqQzDeyXtP79zkvFD3"
        for bad in (
            KEY[:-1] + "W",
            KEY[3:],
            "BTS",
            "",
            None,
            7,
            off_curve,
            "TEST" + KEY[3:],
            private,
            KEY + "0" * 5000,
        ):
            with self.assertRaises(ValueError):
                chain.public_key_bytes(bad)


class Register(Case):
    def test_creates_the_account_the_visitor_asked_for(self):
        faucet = self.faucet()
        offer = faucet.offer("203.0.113.5")
        self.assertEqual(len(set(offer["names"])), 3)
        result = faucet.register(
            self.request(offer, offer["names"][1], active_key=OTHER), "203.0.113.5"
        )
        self.assertEqual(result["account"]["name"], offer["names"][1])
        [[[_, op]]] = [tx["operations"] for tx in self.node.sent]
        self.assertEqual(
            (op["name"], op["registrar"], op["referrer"]),
            (offer["names"][1], "1.2.100", "1.2.100"),
        )
        self.assertEqual(
            (op["owner"]["key_auths"], op["active"]["key_auths"]),
            ([[KEY, 1]], [[OTHER, 1]]),
        )
        self.assertEqual(op["options"]["voting_account"], "1.2.5")
        self.assertEqual(
            faucet.store.summary(), {"created": {"accounts": 1, "fees": 489819}}
        )

    def test_only_offered_names(self):
        faucet = self.faucet()
        offer, another = faucet.offer("a"), faucet.offer("a")
        for request in (
            self.request(offer, another["names"][0]),
            {**self.request(offer), "offer": None},
            self.request(offer, "binance-support-24"),
            self.request(offer, name="payer2"),
            self.request(offer, name=["x"]),
            self.request(offer, owner_key="nonsense"),
            {"name": offer["names"][0]},
            None,
            [],
            "x",
        ):
            self.refused(400, faucet.register, request, "a")
        self.now += 31 * 60
        self.refused(400, faucet.register, self.request(offer), "a")
        self.assertEqual(self.node.sent, [])

    def test_one_account_for_each_offer_and_name(self):
        faucet = self.faucet()
        offer = faucet.offer("a")
        faucet.register(self.request(offer), "a")
        self.assertIn(
            "already been used",
            self.refused(
                429, faucet.register, self.request(offer, offer["names"][1]), "a"
            ),
        )
        # Try to register with no offer
        self.refused(400, faucet.register, {**self.request(offer), "offer": None}, "a")
        # Try to register with an invalid offer signature
        bad_offer = names.make_offer(b"x" * 32, offer["names"], NOW + 60)
        req = self.request(offer)
        req["offer"] = bad_offer
        self.refused(400, faucet.register, req, "a")
        self.assertEqual(len(self.node.sent), 1)

    def test_wordlist_scheme_registration(self):
        faucet = self.faucet(naming_scheme="wordlist")
        offer = faucet.offer("203.0.113.5")
        self.assertEqual(len(set(offer["names"])), 3)
        for name in offer["names"]:
            self.assertRegex(name, r"^[a-z]+-[a-z]+-[2-9]{2}$")
        result = faucet.register(
            self.request(offer, offer["names"][1], active_key=OTHER), "203.0.113.5"
        )
        self.assertEqual(result["account"]["name"], offer["names"][1])

    def test_limits(self):
        faucet = self.faucet(
            accounts_per_network_per_day=1, accounts_per_day=2, accounts_in_total=3
        )

        def go(address):
            return faucet.register(self.request(faucet.offer(address)), address)

        go("2001:db8:1:1::1")
        self.assertIn(
            "Your network", self.refused(429, go, "2001:db8:1:1:ffff::9")
        )  # same /64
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
        faucet.offer("203.0.113.5"), faucet.offer("203.0.113.5"), faucet.offer(
            "203.0.113.6"
        )
        self.refused(429, faucet.offer, "203.0.113.5")
        self.now += 3600
        faucet.offer("203.0.113.5")

    def test_registration_hourly_limit(self):
        faucet = self.faucet(
            accounts_per_network_per_hour=2, accounts_per_network_per_day=100
        )
        for _ in range(2):
            faucet.register(self.request(faucet.offer("203.0.113.5")), "203.0.113.5")
        self.refused(
            429,
            faucet.register,
            self.request(faucet.offer("203.0.113.5")),
            "203.0.113.5",
        )
        faucet.register(self.request(faucet.offer("203.0.113.6")), "203.0.113.6")
        self.now += 3600
        self.node.time += 3600
        faucet.register(self.request(faucet.offer("203.0.113.5")), "203.0.113.5")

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
        self.assertGreater(
            self.node.time, NOW + 36
        )  # waited until it had certainly run out

    def test_network_lost_after_sending(self):
        self.node.reply = chain.ChainError("timed out")
        real = self.node.account
        self.node.account = lambda name: (
            real(name) if name == "payer" else self.fail_to_answer()
        )
        faucet, result = self.go()
        self.assertEqual(
            (result, faucet.store.summary()["unknown"]["accounts"]), (504, 1)
        )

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

    def test_check_reports_unreachable_node_instead_of_crashing(self):
        """faucet check must report a plain problem, not raise a traceback."""
        faucet = self.faucet()
        self.node.account = lambda name: self.fail_to_answer()
        _, problems = faucet.check()
        self.assertTrue(problems)


class Web(Case):
    def call(self, app, method, path, body=None, **environ):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        seen = {}

        def start(status, headers):
            seen.update(status=int(status[:3]), headers=dict(headers))

        out = b"".join(
            app(
                {
                    "REQUEST_METHOD": method,
                    "PATH_INFO": path,
                    "CONTENT_TYPE": "application/json",
                    "CONTENT_LENGTH": str(len(data)),
                    "wsgi.input": io.BytesIO(data),
                    "REMOTE_ADDR": "127.0.0.1",
                    **environ,
                },
                start,
            )
        )
        return seen["status"], json.loads(out) if out else None, seen["headers"]

    def test_the_two_steps(self):
        app = create_app(self.faucet())
        status, offer, headers = self.call(
            app, "POST", "/api/v1/names", HTTP_ORIGIN="https://wallet.example"
        )
        self.assertEqual(
            (status, headers["Access-Control-Allow-Origin"]),
            (200, "https://wallet.example"),
        )
        body = {
            "account": {**self.request(offer), "refcode": None, "referrer": None}
        }  # what the wallet sends
        status, result, _ = self.call(
            app, "POST", "/api/v1/accounts", body, HTTP_ORIGIN="https://wallet.example"
        )
        self.assertEqual((status, result["account"]["name"]), (201, offer["names"][0]))

    def test_everything_else(self):
        app = create_app(self.faucet())
        origin = {"HTTP_ORIGIN": "https://wallet.example"}
        for status, *request in (
            (404, "GET", "/x"),
            (405, "GET", "/api/v1/names"),
            (400, "POST", "/api/v1/accounts", b"{"),
            (400, "POST", "/api/v1/accounts", []),
            (400, "POST", "/api/v1/accounts", b"[" * 8000),
            (413, "POST", "/api/v1/accounts", b" " * 9000),
            (200, "GET", "/"),
        ):
            self.assertEqual(self.call(app, *request, **origin)[0], status, request[:2])
        self.assertEqual(
            self.call(
                app, "POST", "/api/v1/accounts", {}, CONTENT_TYPE="text/plain", **origin
            )[0],
            415,
        )
        status, body, headers = self.call(app, "OPTIONS", "/api/v1/names", **origin)
        self.assertEqual((status, body), (204, None))
        self.assertEqual(
            headers["Access-Control-Allow-Origin"], "https://wallet.example"
        )

    def test_strict_origin_binding(self):
        app = create_app(self.faucet())
        for origin in (None, "https://evil.example"):
            extra = {} if origin is None else {"HTTP_ORIGIN": origin}
            for method, path in (
                ("POST", "/api/v1/names"),
                ("POST", "/api/v1/accounts"),
                ("OPTIONS", "/api/v1/names"),
            ):
                status, body, headers = self.call(app, method, path, **extra)
                self.assertEqual(status, 403, (origin, method, path))
                self.assertEqual(
                    body["error"]["base"][0],
                    "This faucet only serves its configured wallets.",
                )
                self.assertNotIn("Access-Control-Allow-Origin", headers)
        # The root info endpoint stays readable without an origin.
        self.assertEqual(self.call(app, "GET", "/")[0], 200)

    def test_request_rate_limit_per_hour(self):
        """Raw API requests per network per hour are capped."""
        app = create_app(
            self.faucet(
                requests_per_network_per_hour=1,
                requests_per_network_per_day=1000,
            )
        )
        origin = {"HTTP_ORIGIN": "https://wallet.example"}
        self.assertEqual(self.call(app, "POST", "/api/v1/names", **origin)[0], 200)
        status, body, _ = self.call(app, "POST", "/api/v1/names", **origin)
        self.assertEqual(status, 429)
        self.assertIn("Too many requests", body["error"]["base"][0])

    def test_request_rate_limit_per_day(self):
        """Raw API requests per network per day are capped."""
        app = create_app(
            self.faucet(
                requests_per_network_per_hour=1000,
                requests_per_network_per_day=1,
            )
        )
        origin = {"HTTP_ORIGIN": "https://wallet.example"}
        self.assertEqual(self.call(app, "POST", "/api/v1/names", **origin)[0], 200)
        status, body, _ = self.call(app, "POST", "/api/v1/names", **origin)
        self.assertEqual(status, 429)
        self.assertIn("Too many requests", body["error"]["base"][0])

    def test_failure_based_blocking(self):
        """A network that keeps getting refusals is blocked for the rest of the hour."""
        app = create_app(self.faucet(max_refusals_per_hour=1))
        # First refusal (no origin) is recorded but not yet blocked.
        self.call(app, "POST", "/api/v1/names")
        # Second refusal pushes over the limit -> blocked.
        status, body, _ = self.call(app, "POST", "/api/v1/names")
        self.assertEqual(status, 429)
        self.assertIn("Too many failed requests", body["error"]["base"][0])

    def test_an_unreachable_network_is_reported_plainly(self):
        app = create_app(self.faucet())
        self.node.name_starts = lambda prefix: WhatHappened.fail_to_answer()
        status, body, _ = self.call(
            app, "POST", "/api/v1/names", HTTP_ORIGIN="https://wallet.example"
        )
        self.assertEqual(status, 503)
        self.assertNotIn("offline", body["error"]["base"][0])

    def test_visitors_cannot_fake_their_address(self):
        def address(remote, forwarded):
            return visitor_address(
                {"REMOTE_ADDR": remote, "HTTP_X_FORWARDED_FOR": forwarded},
                ["127.0.0.1"],
            )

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
        for wrong in (
            example + "\nmaxfee = 1",
            example.replace('"preview"\n', '"Live"\n'),
            example.replace('"preview"\n', '"live"\n'),
            example.replace("max_fee = 10 ", "max_fee = -1 "),
            example.replace("accounts_per_day = 25", 'accounts_per_day = "25"'),
        ):
            path.write_text(wrong)
            self.assertRaises((ValueError, TypeError), load, path)

    def test_pow_cpu_config(self):
        example = (Path(__file__).parent.parent / "config.example.toml").read_text()
        path = self.folder / "config.toml"
        for val in ("0", "1", "20", "32"):
            text = example.replace("pow_cpu = 0", f"pow_cpu = {val}")
            path.write_text(text)
            config = load(path)
            self.assertEqual(config.pow_cpu, int(val))
        # Invalid values
        for val in ("-1", "33", '"high"'):
            text = example.replace("pow_cpu = 0", f"pow_cpu = {val}")
            path.write_text(text)
            self.assertRaises((ValueError, TypeError), load, path)

    def test_pow_ram_config(self):
        example = (Path(__file__).parent.parent / "config.example.toml").read_text()
        path = self.folder / "config.toml"
        for val in ("0", "1024", "1048576"):
            text = example.replace("pow_ram_kib = 0", f"pow_ram_kib = {val}")
            path.write_text(text)
            config = load(path)
            self.assertEqual(config.pow_ram_kib, int(val))
        for val in ("-1", "1048577", '"lots"'):
            text = example.replace("pow_ram_kib = 0", f"pow_ram_kib = {val}")
            path.write_text(text)
            self.assertRaises((ValueError, TypeError), load, path)

    def test_pow_ram_iterations_config(self):
        example = (Path(__file__).parent.parent / "config.example.toml").read_text()
        path = self.folder / "config.toml"
        for val in ("1", "10", "100"):
            text = example.replace(
                "pow_ram_iterations = 1", f"pow_ram_iterations = {val}"
            )
            path.write_text(text)
            config = load(path)
            self.assertEqual(config.pow_ram_iterations, int(val))
        for val in ("0", "101", '"many"'):
            text = example.replace(
                "pow_ram_iterations = 1", f"pow_ram_iterations = {val}"
            )
            path.write_text(text)
            self.assertRaises((ValueError, TypeError), load, path)

    def test_fingerprint_requires_fields_when_enabled(self):
        """Test that fingerprint_enabled=True requires non-empty fingerprint_fields."""
        example = (Path(__file__).parent.parent / "config.example.toml").read_text()
        path = self.folder / "config.toml"
        # fingerprint_enabled without fingerprint_fields should fail
        text = example + "\nfingerprint_enabled = true\n"
        path.write_text(text)
        self.assertRaises(ValueError, load, path)
        # fingerprint_enabled with fingerprint_fields should work
        text = (
            example
            + '\nfingerprint_enabled = true\nfingerprint_fields = ["user-agent"]\n'
        )
        path.write_text(text)
        config = load(path)
        self.assertTrue(config.fingerprint_enabled)
        self.assertEqual(config.fingerprint_fields, ["user-agent"])


class Pow(Case):
    def test_cpu_pow_challenge_and_verify(self):
        from faucet import pow as pow_module

        secret = b"s" * 32
        client_id = "test-client-123"
        difficulty = 16  # low for fast test

        challenge_bytes = pow_module.cpu_challenge(secret, client_id, difficulty)
        self.assertTrue(challenge_bytes.startswith(pow_module.CPU_PREFIX))

        # Find a valid solution
        solution = None
        for nonce in range(1000000):
            if pow_module.cpu_verify(secret, client_id, challenge_bytes, nonce):
                solution = nonce
                break
        self.assertIsNotNone(solution, "Should find a solution")

        # Verify the solution works
        self.assertTrue(
            pow_module.cpu_verify(secret, client_id, challenge_bytes, solution)
        )

        # Wrong solution should fail
        self.assertFalse(
            pow_module.cpu_verify(secret, client_id, challenge_bytes, solution + 1)
        )

        # Wrong client should fail
        self.assertFalse(
            pow_module.cpu_verify(secret, "other-client", challenge_bytes, solution)
        )

    def test_ram_pow_challenge_and_verify(self):
        from faucet import pow as pow_module

        secret = b"s" * 32
        client_id = "test-client-123"
        memory_kib = 64  # small for fast test
        iterations = 1

        challenge_bytes = pow_module.ram_challenge(
            secret, client_id, memory_kib, iterations
        )
        self.assertTrue(challenge_bytes.startswith(pow_module.RAM_PREFIX))

        # Compute the correct proof - need to extract core (skip prefix)
        prefix_len = len(pow_module.RAM_PREFIX)
        core = challenge_bytes[prefix_len:]
        proof = pow_module._ram_compute(core, memory_kib, iterations)
        self.assertEqual(len(proof), 32)

        # Verify the solution works
        self.assertTrue(
            pow_module.ram_verify(secret, client_id, challenge_bytes, proof)
        )

        # Wrong proof should fail
        bad_proof = bytes(x ^ 1 for x in proof)
        self.assertFalse(
            pow_module.ram_verify(secret, client_id, challenge_bytes, bad_proof)
        )

        # Wrong client should fail
        self.assertFalse(
            pow_module.ram_verify(secret, "other-client", challenge_bytes, proof)
        )

    def test_pow_config_enabled(self):
        from faucet import pow as pow_module

        config = pow_module.PowConfig(cpu_difficulty=0, ram_memory_kib=0)
        self.assertFalse(config.any_enabled())

        config = pow_module.PowConfig(cpu_difficulty=20, ram_memory_kib=0)
        self.assertTrue(config.any_enabled())
        self.assertTrue(config.cpu_enabled())
        self.assertFalse(config.ram_enabled())

        config = pow_module.PowConfig(cpu_difficulty=0, ram_memory_kib=1024)
        self.assertTrue(config.any_enabled())
        self.assertFalse(config.cpu_enabled())
        self.assertTrue(config.ram_enabled())

    def test_make_challenge(self):
        from faucet import pow as pow_module

        secret = b"s" * 32
        client_id = "test-client-123"

        # Both disabled
        config = pow_module.PowConfig(cpu_difficulty=0, ram_memory_kib=0)
        challenge = pow_module.make_challenge(config, secret, client_id)
        self.assertIsNone(challenge)

        # CPU only
        config = pow_module.PowConfig(cpu_difficulty=16, ram_memory_kib=0)
        challenge = pow_module.make_challenge(config, secret, client_id)
        self.assertIsNotNone(challenge)
        self.assertIn("cpu", challenge)
        self.assertEqual(challenge["cpu"]["difficulty"], 16)

        # RAM only
        config = pow_module.PowConfig(cpu_difficulty=0, ram_memory_kib=64)
        challenge = pow_module.make_challenge(config, secret, client_id)
        self.assertIsNotNone(challenge)
        self.assertIn("ram", challenge)
        self.assertEqual(challenge["ram"]["memory_kib"], 64)

        # Both
        config = pow_module.PowConfig(cpu_difficulty=16, ram_memory_kib=64)
        challenge = pow_module.make_challenge(config, secret, client_id)
        self.assertIsNotNone(challenge)
        self.assertIn("cpu", challenge)
        self.assertIn("ram", challenge)

    def test_verify_solution(self):
        from faucet import pow as pow_module

        secret = b"s" * 32
        client_id = "test-client-123"

        # CPU only
        config = pow_module.PowConfig(cpu_difficulty=16, ram_memory_kib=0)
        challenge = pow_module.make_challenge(config, secret, client_id)
        # Find solution
        for nonce in range(1000000):
            if pow_module.cpu_verify(
                secret, client_id, bytes.fromhex(challenge["cpu"]["challenge"]), nonce
            ):
                solution = {"cpu": nonce}
                break
        self.assertTrue(
            pow_module.verify_solution(config, secret, client_id, challenge, solution)
        )

        # RAM only
        config = pow_module.PowConfig(cpu_difficulty=0, ram_memory_kib=64)
        challenge = pow_module.make_challenge(config, secret, client_id)
        prefix_len = len(pow_module.RAM_PREFIX)
        core = bytes.fromhex(challenge["ram"]["challenge"])[prefix_len:]
        proof = pow_module._ram_compute(core, 64, 1)
        solution = {"ram": proof.hex()}
        self.assertTrue(
            pow_module.verify_solution(config, secret, client_id, challenge, solution)
        )

    def test_faucet_cpu_pow_integration(self):
        """Test CPU PoW through the full faucet flow."""
        from faucet import pow as pow_module

        faucet = self.faucet(pow_cpu=16, pow_ram_kib=0)
        offer = faucet.offer("203.0.113.5")
        self.assertIn("pow", offer)
        self.assertIn("cpu", offer["pow"])

        # Find a valid CPU solution
        challenge_hex = offer["pow"]["cpu"]["challenge"]
        # The faucet uses _client(address, hour) where hour = now // 3600
        hour = int(self.now // 3600)
        client_id = faucet._client("203.0.113.5", hour)

        solution = None
        for nonce in range(500000):
            if pow_module.cpu_verify(
                faucet.store.secret, client_id, bytes.fromhex(challenge_hex), nonce
            ):
                solution = nonce
                break
        self.assertIsNotNone(solution)

        # Register with the solution
        request = self.request(offer)
        request["pow"] = {"cpu": solution}
        result = faucet.register(request, "203.0.113.5")
        self.assertIn("account", result)

    def test_faucet_cpu_pow_survives_hour_rollover(self):
        """A PoW solution must still verify when registration lands in the next hour.

        The challenge is bound to the offer-creation hour; verification must use the
        same hour (from the offer's issued time), not the expiry hour, so a visitor
        who registers near the end of the offer window isn't rejected.
        """
        from faucet import pow as pow_module

        self.now = NOW + 3500  # 58m20s into the hour
        self.node.time = self.now
        faucet = self.faucet(pow_cpu=16, pow_ram_kib=0)
        offer = faucet.offer("203.0.113.5")
        self.assertIn("cpu", offer["pow"])
        # issued is the creation hour (500000); expires rolls into the next hour (500001)
        token = names.read_offer(faucet.store.secret, offer["offer"], self.now)
        self.assertEqual(int(token["issued"] // 3600), 500000)
        self.assertEqual(int(offer["expires"] // 3600), 500001)

        # Find a valid solution against the challenge's own hour
        challenge_hex = offer["pow"]["cpu"]["challenge"]
        client_id = faucet._client("203.0.113.5", int(token["issued"] // 3600))
        solution = None
        for nonce in range(500000):
            if pow_module.cpu_verify(
                faucet.store.secret, client_id, bytes.fromhex(challenge_hex), nonce
            ):
                solution = nonce
                break
        self.assertIsNotNone(solution)

        # Register an hour later, while the offer is still valid
        self.now = NOW + 3600
        self.node.time = self.now
        request = self.request(offer)
        request["pow"] = {"cpu": solution}
        result = faucet.register(request, "203.0.113.5")
        self.assertIn("account", result)

    def test_faucet_ram_pow_integration(self):
        """Test RAM PoW through the full faucet flow."""
        from faucet import pow as pow_module

        faucet = self.faucet(pow_cpu=0, pow_ram_kib=64, pow_ram_iterations=1)
        offer = faucet.offer("203.0.113.5")
        self.assertIn("pow", offer)
        self.assertIn("ram", offer["pow"])

        challenge_hex = offer["pow"]["ram"]["challenge"]
        hour = int(self.now // 3600)
        faucet._client("203.0.113.5", hour)  # advance store state

        # Compute proof - extract core (skip prefix)
        prefix_len = len(pow_module.RAM_PREFIX)
        core = bytes.fromhex(challenge_hex)[prefix_len:]
        proof = pow_module._ram_compute(core, 64, 1)
        request = self.request(offer)
        request["pow"] = {"ram": proof.hex()}
        result = faucet.register(request, "203.0.113.5")
        self.assertIn("account", result)

    def test_faucet_rejects_invalid_pow(self):
        """Test that faucet rejects invalid PoW solutions."""
        faucet = self.faucet(pow_cpu=16, pow_ram_kib=0)
        offer = faucet.offer("203.0.113.5")

        # Try with wrong solution
        request = self.request(offer)
        request["pow"] = {"cpu": 12345}  # invalid
        self.assertIn(
            "Invalid Proof of Work",
            self.refused(400, faucet.register, request, "203.0.113.5"),
        )

    def test_faucet_requires_pow_when_enabled(self):
        """Test that faucet requires PoW when enabled."""
        faucet = self.faucet(pow_cpu=16, pow_ram_kib=0)
        offer = faucet.offer("203.0.113.5")

        # Try without PoW solution
        request = self.request(offer)
        # Don't include pow field
        self.assertIn(
            "Proof of Work solution required",
            self.refused(400, faucet.register, request, "203.0.113.5"),
        )

    def test_honeypot_rejects_bot(self):
        """Test that honeypot fields reject bots."""
        faucet = self.faucet(honeypot_fields=("website", "url"))
        offer = faucet.offer("203.0.113.5")

        # Try with honeypot field filled
        request = self.request(offer)
        request["website"] = "http://example.com"
        self.assertIn(
            "Invalid request",
            self.refused(400, faucet.register, request, "203.0.113.5"),
        )

        # Try with other honeypot field
        request = self.request(offer)
        request["url"] = "http://example.com"
        self.assertIn(
            "Invalid request",
            self.refused(400, faucet.register, request, "203.0.113.5"),
        )

        # Without honeypot fields should work
        request = self.request(offer)
        result = faucet.register(request, "203.0.113.5")
        self.assertIn("account", result)

    def test_min_offer_age_rejects_too_fast(self):
        """Test that min_offer_age_seconds rejects immediate registration."""
        faucet = self.faucet(min_offer_age_seconds=60)
        offer = faucet.offer("203.0.113.5")

        # Try to register immediately (offer just created)
        request = self.request(offer)
        self.assertIn(
            "Please wait", self.refused(429, faucet.register, request, "203.0.113.5")
        )

        # Advance time past min_offer_age_seconds
        self.now += 61
        self.node.time += 61
        request = self.request(offer)
        result = faucet.register(request, "203.0.113.5")
        self.assertIn("account", result)

    def test_min_offer_age_disabled_by_default(self):
        """Test that min_offer_age_seconds=0 allows immediate registration."""
        faucet = self.faucet(min_offer_age_seconds=0)
        offer = faucet.offer("203.0.113.5")

        # Should work immediately
        request = self.request(offer)
        result = faucet.register(request, "203.0.113.5")
        self.assertIn("account", result)

    def test_fingerprint_rate_limit_per_hour(self):
        """Test fingerprint rate limiting per hour."""
        faucet = self.faucet(
            fingerprint_enabled=True,
            fingerprint_fields=("user-agent",),
            fingerprint_per_hour=2,
            fingerprint_per_day=100,
            # Disable IP-based limits
            accounts_per_network_per_hour=100,
            accounts_per_network_per_day=100,
            offers_per_network_per_hour=100,
        )

        # First registration - get new offer each time
        offer1 = faucet.offer("203.0.113.5")
        request = self.request(offer1, name=offer1["names"][0])
        result = faucet.register(request, "203.0.113.5", {"user-agent": "test-agent"})
        self.assertIn("account", result)

        # Second registration - new offer
        offer2 = faucet.offer("203.0.113.5")
        request = self.request(offer2, name=offer2["names"][0])
        result = faucet.register(request, "203.0.113.5", {"user-agent": "test-agent"})
        self.assertIn("account", result)

        # Third should be rate limited
        offer3 = faucet.offer("203.0.113.5")
        request = self.request(offer3, name=offer3["names"][0])
        self.assertIn(
            "fingerprint",
            self.refused(
                429,
                faucet.register,
                request,
                "203.0.113.5",
                {"user-agent": "test-agent"},
            ).lower(),
        )

    def test_fingerprint_rate_limit_per_day(self):
        """Test fingerprint rate limiting per day."""
        faucet = self.faucet(
            fingerprint_enabled=True,
            fingerprint_fields=("user-agent",),
            fingerprint_per_hour=100,
            fingerprint_per_day=2,
            # Disable IP-based limits
            accounts_per_network_per_hour=100,
            accounts_per_network_per_day=100,
            offers_per_network_per_hour=100,
        )

        # First registration
        offer1 = faucet.offer("203.0.113.5")
        request = self.request(offer1, name=offer1["names"][0])
        result = faucet.register(request, "203.0.113.5", {"user-agent": "test-agent"})
        self.assertIn("account", result)

        # Second registration
        offer2 = faucet.offer("203.0.113.5")
        request = self.request(offer2, name=offer2["names"][0])
        result = faucet.register(request, "203.0.113.5", {"user-agent": "test-agent"})
        self.assertIn("account", result)

        # Third should be rate limited
        offer3 = faucet.offer("203.0.113.5")
        request = self.request(offer3, name=offer3["names"][0])
        self.assertIn(
            "fingerprint",
            self.refused(
                429,
                faucet.register,
                request,
                "203.0.113.5",
                {"user-agent": "test-agent"},
            ).lower(),
        )

    def test_fingerprint_disabled_by_default(self):
        """Test that fingerprinting is disabled by default."""
        faucet = self.faucet(fingerprint_enabled=False)
        offer = faucet.offer("203.0.113.5")

        # Should work without fingerprint
        request = self.request(offer)
        result = faucet.register(request, "203.0.113.5")
        self.assertIn("account", result)

    def test_fingerprint_still_applies_without_headers(self):
        """Test that fingerprint rate limiting applies even when headers are missing."""
        faucet = self.faucet(
            fingerprint_enabled=True,
            fingerprint_fields=("user-agent",),
            fingerprint_per_hour=1,
            fingerprint_per_day=100,
            # Disable IP-based limits
            accounts_per_network_per_hour=100,
            accounts_per_network_per_day=100,
            offers_per_network_per_hour=100,
        )

        # First registration with no headers - succeeds (first use of empty fingerprint)
        offer1 = faucet.offer("203.0.113.5")
        request = self.request(offer1, name=offer1["names"][0])
        result = faucet.register(request, "203.0.113.5", {})
        self.assertIn("account", result)

        # Second registration with no headers - refused (empty fingerprint limit hit)
        offer2 = faucet.offer("203.0.113.5")
        request = self.request(offer2, name=offer2["names"][0])
        self.assertIn(
            "fingerprint",
            self.refused(
                429,
                faucet.register,
                request,
                "203.0.113.5",
                {},
            ).lower(),
        )

    def test_fingerprint_different_agents_different_limits(self):
        """Test that different fingerprints have separate limits."""
        faucet = self.faucet(
            fingerprint_enabled=True,
            fingerprint_fields=("user-agent",),
            fingerprint_per_hour=1,
            fingerprint_per_day=100,
            # Disable IP-based limits
            accounts_per_network_per_hour=100,
            accounts_per_network_per_day=100,
            offers_per_network_per_hour=100,
        )

        # First agent - new offer
        offer1 = faucet.offer("203.0.113.5")
        request = self.request(offer1, name=offer1["names"][0])
        result = faucet.register(request, "203.0.113.5", {"user-agent": "agent-1"})
        self.assertIn("account", result)

        # Second agent should have its own limit - new offer
        offer2 = faucet.offer("203.0.113.5")
        request = self.request(offer2, name=offer2["names"][0])
        result = faucet.register(request, "203.0.113.5", {"user-agent": "agent-2"})
        self.assertIn("account", result)

    def test_combined_spam_defenses(self):
        """Test that multiple spam defenses work together."""
        faucet = self.faucet(
            honeypot_fields=("website",),
            min_offer_age_seconds=30,
            fingerprint_enabled=True,
            fingerprint_fields=("user-agent",),
            fingerprint_per_hour=5,
            # Disable IP-based limits for this test
            accounts_per_network_per_hour=100,
            accounts_per_network_per_day=100,
            offers_per_network_per_hour=100,
        )

        # Try with honeypot - should fail
        offer1 = faucet.offer("203.0.113.5")
        request = self.request(offer1)
        request["website"] = "http://bot.com"
        self.assertIn(
            "Invalid request",
            self.refused(400, faucet.register, request, "203.0.113.5"),
        )

        # Try too fast - should fail (same offer, created just now)
        offer2 = faucet.offer("203.0.113.5")
        request = self.request(offer2)
        self.assertIn(
            "Please wait",
            self.refused(
                429,
                faucet.register,
                request,
                "203.0.113.5",
                {"user-agent": "test-agent"},
            ),
        )

        # Wait and try valid with SAME offer - should succeed
        self.now += 31
        self.node.time += 31
        request = self.request(offer2)  # Use same offer2
        result = faucet.register(request, "203.0.113.5", {"user-agent": "test-agent"})
        self.assertIn("account", result)

    def test_failed_validation_does_not_consume_fingerprint_quota(self):
        """A failed validation must not eat the visitor's fingerprint quota.

        Only a genuine registration attempt (one that passes validation) may
        increment the fingerprint counter. A mistyped key or bad offer should be
        refused for its own reason, not for quota exhaustion.
        """
        faucet = self.faucet(
            fingerprint_enabled=True,
            fingerprint_fields=("user-agent",),
            fingerprint_per_hour=1,
            fingerprint_per_day=100,
            # Disable IP-based limits for this test
            accounts_per_network_per_hour=100,
            accounts_per_network_per_day=100,
            offers_per_network_per_hour=100,
        )

        # First valid registration consumes the single hourly fingerprint slot.
        offer = faucet.offer("203.0.113.5")
        result = faucet.register(
            self.request(offer, name=offer["names"][0]),
            "203.0.113.5",
            {"user-agent": "agent"},
        )
        self.assertIn("account", result)

        # A second registration with an invalid key is refused for the key, not
        # for fingerprint quota exhaustion (the failed attempt did not consume a slot).
        bad = self.request(offer, name=offer["names"][1], owner_key="nonsense")
        reason = self.refused(
            400,
            faucet.register,
            bad,
            "203.0.113.5",
            {"user-agent": "agent"},
        )
        self.assertIn("public key", reason)
        self.assertNotIn("fingerprint", reason)


if __name__ == "__main__":
    unittest.main()

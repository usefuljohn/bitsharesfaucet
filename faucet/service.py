"""The faucet's rules: which names it gives out, to whom, and when it spends money."""

import hashlib
import hmac
import ipaddress
import logging
import time
from datetime import timedelta

from . import chain, names
from . import pow as pow_module
from .store import LimitReached, Limits

log = logging.getLogger("faucet")
UNIT = 100_000  # BTS has five decimals
LIFETIME = 30  # seconds the network has to accept a registration
KEYS = ("owner_key", "active_key", "memo_key")


class Refused(Exception):
    """A plain-language reason to show the visitor."""

    def __init__(self, reason, status=400):
        super().__init__(reason)
        self.status = status


class Faucet:
    """The faucet's rules: which names it gives out, to whom, and when it spends money."""

    def __init__(
        self, config, node, store, signer=None, clock=time.time, sleep=time.sleep
    ):
        if config.mode == "live" and signer is None:
            raise ValueError("live mode needs a signer")
        self.config, self.node, self.store = config, node, store
        self.signer, self.clock, self.sleep = signer, clock, sleep
        self._registrar = self._referrer = None

    # ---- names ----

    def offer(self, address):
        """Three free names, and the note that lets the visitor register one of them."""
        now = self.clock()
        self._within_limit(
            self.store.count_offer,
            self._client(address, int(now // 3600)),
            int(now // 3600),
            self.config.offers_per_network_per_hour,
        )
        found = {}
        for _ in range(40):
            name = names.random_name_for_scheme(self.config.naming_scheme)
            if name not in found and self._is_free(name):
                found[name] = name
            if len(found) == 3:
                expires = now + self.config.offer_minutes * 60
                choice = list(found.values())
                # Generate PoW challenge if enabled
                pow_config = pow_module.PowConfig(
                    cpu_difficulty=self.config.pow_cpu,
                    ram_memory_kib=self.config.pow_ram_kib,
                    ram_iterations=self.config.pow_ram_iterations,
                )
                client_id = self._client(address, int(now // 3600))
                pow_challenge = pow_module.make_challenge(
                    pow_config, self.store.secret, client_id
                )

                offer = names.make_offer(
                    self.store.secret, choice, expires, pow_challenge, issued=now
                )
                result = {
                    "names": choice,
                    "expires_in": self.config.offer_minutes * 60,
                    "offer": offer,
                }
                if pow_challenge:
                    result["pow"] = pow_challenge
                return result
        raise Refused("No free names were found. Please try again.", 503)

    def _is_free(self, name):
        """Check if a name is free (not used and not on chain)."""
        pair = names.word_pair_for_scheme(name, self.config.naming_scheme)
        return (
            pair is not None
            and not self.store.pair_used(pair)
            and not self.node.name_starts(pair)
        )

    def _pair_free(self, pair):
        """Check if a word pair is free."""
        return not self.store.pair_used(pair) and not self.node.name_starts(pair)

    # ---- accounts ----

    def validate(self, account, address, fingerprint=None):
        """Validate an offered name and its proof-of-work.

        Returns (name, keys, offer, pair). Raises Refused if anything is invalid.
        """
        name, keys = self._checked(account)
        offer = names.read_offer(self.store.secret, account.get("offer"), self.clock())
        if offer is None or name not in offer["names"]:
            raise Refused(
                "Please choose one of the names this faucet offered you. Offers last "
                f"{self.config.offer_minutes} minutes."
            )

        # Honeypot check: cheap, catches form-spam bots before any expensive work.
        # Real wallets never send these fields, so this costs humans nothing.
        if self.config.honeypot_fields:
            for field in self.config.honeypot_fields:
                if account.get(field):
                    raise Refused("Invalid request.", 400)

        # Minimum offer age: humans need seconds to read names and copy keys;
        # bots register in milliseconds. A short delay stops instant bots without
        # annoying a person who is filling in their wallet.
        if self.config.min_offer_age_seconds > 0:
            issued = offer.get("issued")
            if issued is None:
                raise Refused("Offer missing timestamp. Please request new names.", 400)
            age = self.clock() - issued
            if age < self.config.min_offer_age_seconds:
                remaining = self.config.min_offer_age_seconds - int(age)
                raise Refused(
                    f"Please wait {remaining} second(s) before registering.", 429
                )

        pair = names.word_pair_for_scheme(name, self.config.naming_scheme)
        if pair is None or not self._pair_free(pair):
            raise Refused(
                "That name has just been taken. Please ask for new names.", 409
            )

        # Proof of Work: the most expensive check, so it runs LAST. A mistyped key,
        # a forged offer, a honeypot field, a too-fast retry, or a taken name is
        # rejected here before any PoW is ever verified. Humans only solve a
        # challenge once every cheaper check has passed.
        if "pow" in offer:
            pow_solution = account.get("pow")
            if not pow_solution:
                raise Refused("Proof of Work solution required.", 400)
            pow_config = pow_module.PowConfig(
                cpu_difficulty=self.config.pow_cpu,
                ram_memory_kib=self.config.pow_ram_kib,
                ram_iterations=self.config.pow_ram_iterations,
            )
            # Bind to the hour the offer was issued (not its expiry hour), so a
            # visitor who registers near the end of the window isn't rejected when
            # the clock has rolled into a new hour in the meantime.
            client_id = self._client(
                address,
                int(offer.get("issued", offer["expires"]) // 3600),
            )
            if not pow_module.verify_solution(
                pow_config, self.store.secret, client_id, offer["pow"], pow_solution
            ):
                raise Refused("Invalid Proof of Work solution.", 400)

        return name, keys, offer, pair

    def reserve_slot(self, name, pair, offer_id, address, fingerprint=None):
        """Reserve a place under all limits before anything is sent."""
        day = int(self.clock() // 86400)
        hour = int(self.clock() // 3600)
        # Browser fingerprinting: rate limit by fingerprint hash before spending.
        if self.config.fingerprint_enabled:
            fp_client = self._fingerprint_client(fingerprint or {})
            if self.config.fingerprint_per_hour > 0:
                self._within_limit(
                    self.store.count_registration,
                    fp_client,
                    hour,
                    self.config.fingerprint_per_hour,
                    "This fingerprint has had its free accounts for this hour. "
                    "Please try again later.",
                )
            if self.config.fingerprint_per_day > 0:
                self._within_limit(
                    self.store.count_registration_day,
                    fp_client,
                    day,
                    self.config.fingerprint_per_day,
                )
        self._within_limit(
            self.store.count_registration,
            self._client(address, hour),
            hour,
            self.config.accounts_per_network_per_hour,
        )
        self._within_limit(
            self.store.reserve,
            name,
            pair,
            offer_id,
            self._client(address, day),
            day,
            Limits(
                self.config.accounts_per_network_per_day,
                self.config.accounts_per_day,
                self.config.accounts_in_total,
            ),
        )

    def check_request_limits(self, address):
        """Refuse if this network is making too many raw API requests.

        Runs before any business logic, so scanners and bots are stopped at the
        door while humans making a handful of requests are unaffected. Counts
        every /api hit, not just registrations.
        """
        now = self.clock()
        hour = int(now // 3600)
        day = int(now // 86400)
        self._within_limit(
            self.store.count_request,
            self._client(address, hour),
            hour,
            self.config.requests_per_network_per_hour,
        )
        self._within_limit(
            self.store.count_request_day,
            self._client(address, day),
            day,
            self.config.requests_per_network_per_day,
        )

    def record_refusal(self, address):
        """Record a refusal. Returns True if the network is now blocked.

        A network that keeps getting refusals (bad keys, forged offers, bad
        proof of work) is blocked for the rest of the hour. A typoed key once
        or twice is fine; hammering malformed requests is not.
        """
        if self.config.max_refusals_per_hour <= 0:
            return False
        hour = int(self.clock() // 3600)
        try:
            self.store.count_refusal(
                self._client(address, hour),
                hour,
                self.config.max_refusals_per_hour,
            )
            return False
        except LimitReached:
            return True

    def register(self, account, address, fingerprint=None):
        """Validate an offer and register one of its names for the visitor."""
        name, keys, offer, pair = self.validate(account, address, fingerprint)
        operation = self._operation(name, keys)
        if self.config.mode == "preview":
            return {
                "error": {
                    "base": ["This faucet is being tested, so no account was created."]
                },
                "preview": {
                    "transaction": chain.transaction(operation, self._head(), LIFETIME),
                    "fee": operation["fee"]["amount"] / UNIT,
                },
            }
        self.reserve_slot(name, pair, offer["id"], address, fingerprint)
        try:
            transaction = self._signed(operation)
        except Exception:
            self.store.release(name)  # nothing was sent
            raise
        fee = operation["fee"]["amount"]
        outcome = self._send(transaction, name, keys)
        if outcome == "failed":
            self.store.release(name)
            raise Refused(
                "The network did not accept the registration. Please try again.", 502
            )
        self.store.settle(name, outcome, fee)
        log.info("%s: %s, fee %s BTS", outcome, name, fee / UNIT)
        if outcome == "unknown":
            raise Refused(
                f"The network did not confirm in time. Look up {name} before trying again: "
                "it may have been created.",
                504,
            )
        return {"account": {"name": name, **keys}}

    def _checked(self, account):
        if not isinstance(account, dict):
            raise Refused("The request has no account in it.")
        name = account.get("name")
        if (
            not isinstance(name, str)
            or names.word_pair_for_scheme(name, self.config.naming_scheme) is None
        ):
            if self.config.naming_scheme == "wordlist":
                raise Refused(
                    "Free accounts use a name offered by this faucet, such as maple-river-42."
                )
            raise Refused(
                "Free accounts use a 24-character name offered by this faucet, "
                "such as a1bcdefghijklmnopqrstuvw."
            )
        keys = {}
        for field in KEYS:
            try:
                chain.public_key_bytes(account.get(field))
            except ValueError:
                raise Refused(f"{field} is not a valid BitShares public key.") from None
            keys[field] = account[field]
        return name, keys

    def _operation(self, name, keys):
        registrar, referrer = self._payers()
        operation = chain.account_create(
            name,
            *(keys[field] for field in KEYS),
            registrar["id"],
            referrer["id"],
            round(self.config.referrer_percent * 100),
        )
        operation["fee"]["amount"] = fee = self.node.fee(operation)
        if not 0 <= fee <= self.config.max_fee * UNIT:
            log.error("fee of %s BTS is over max_fee", fee / UNIT)
            raise Refused(
                "Registration costs more than this faucet allows right now.", 503
            )
        return operation

    def _payers(self):
        if self._registrar is None:
            registrar = self.node.account(self.config.registrar)
            referrer = (
                self.node.account(self.config.referrer)
                if self.config.referrer
                else registrar
            )
            if not registrar or not referrer:
                raise chain.ChainError(
                    "the registrar or referrer account does not exist"
                )
            self._registrar, self._referrer = registrar, referrer
        return self._registrar, self._referrer

    def _head(self):
        head = self.node.head()
        if abs(chain.parse_time(head["time"]).timestamp() - self.clock()) > 60:
            raise chain.ChainError("the node's clock is over a minute from ours")
        return head

    def _signed(self, operation):
        # about half of all signatures are in a form the chain refuses; a second later gives another
        head = self._head()
        for extra in range(30):
            transaction = chain.transaction(operation, head, LIFETIME + extra)
            signature = self.signer.sign(
                self.node.chain_id, chain.serialize(transaction)
            )
            if signature:
                return {**transaction, "signatures": [signature]}
        raise chain.ChainError("no usable signature")

    def _send(self, transaction, name, keys):
        """'created', 'failed' or 'unknown'. Trusts what is on the chain, not the node's reply."""
        refused = False
        try:
            self.node.broadcast(transaction)
        except chain.NodeRefused as error:
            log.warning("node refused %s: %s", name, error)
            refused = True
        except chain.ChainError as error:
            log.warning("no clear answer while sending %s: %s", name, error)
        expired = chain.parse_time(transaction["expiration"]) + timedelta(
            seconds=6
        )  # two blocks to be sure
        for _ in range(40):
            try:
                # ask the time first: once it has run out, an account that is still
                # missing will never appear
                too_late = chain.parse_time(self.node.head()["time"]) > expired
                account = self.node.account(name)
                if account:
                    ours = account["owner"]["key_auths"] == [[keys["owner_key"], 1]]
                    return "created" if ours else "failed"
                if refused or too_late:
                    return "failed"
            except chain.ChainError as error:
                log.warning("could not look up %s: %s", name, error)
            self.sleep(2)
        return "unknown"

    # ---- limits ----

    def _client(self, address, period):
        """A stand-in for the visitor's network that can't be reversed without our secret."""
        try:
            ip = ipaddress.ip_address(address)
            ip = getattr(ip, "ipv4_mapped", None) or ip
            network = ipaddress.ip_network(
                (ip, 32 if ip.version == 4 else 64), strict=False
            )
        except ValueError:
            network = "unknown"
        return hmac.new(
            self.store.secret, f"client:{period}:{network}".encode(), hashlib.sha256
        ).hexdigest()[:24]

    def _fingerprint_client(self, fingerprint):
        """Hash a fingerprint dict into a client identifier."""
        # Sort keys for consistent hashing
        parts = [f"{k}:{fingerprint.get(k, '')}" for k in sorted(fingerprint.keys())]
        fingerprint_str = "|".join(parts)
        return hmac.new(
            self.store.secret, f"fp:{fingerprint_str}".encode(), hashlib.sha256
        ).hexdigest()[:24]

    @staticmethod
    def _within_limit(action, *values):
        try:
            return action(*values)
        except LimitReached as limit:
            raise Refused(str(limit), 429) from None

    # ---- the operator's own check ----

    def check(self):
        """Facts to show, and reasons not to run. Only looks; changes nothing."""
        found = []
        try:
            registrar, referrer = self._payers()
            for account in (registrar, referrer):
                if account["lifetime_referrer"] != account["id"]:
                    found.append(f"{account['name']} is not a lifetime member")
            if self.signer:
                active = registrar["active"]
                weight = dict(map(tuple, active["key_auths"])).get(
                    self.signer.public_key, 0
                )
                if weight < active["weight_threshold"]:
                    found.append(
                        "key_file is not an active key that can sign alone for the registrar"
                    )
        except chain.ChainError as error:
            return {}, [f"the BitShares node can't be reached: {error}"]

        sample = "BTS6MRyAjQq8ud7hVNYcfnVPJqcVpscN5So8BhtHuGYqET5GDW5CV"
        example_name = (
            "maple-river-42"
            if self.config.naming_scheme == "wordlist"
            else "a1bcdefghijklmnopqrstuvw"
        )
        try:
            operation = self._operation(example_name, dict.fromkeys(KEYS, sample))
            transaction = chain.transaction(operation, self._head(), LIFETIME)
            if self.node.hex_of(transaction) != chain.serialize(transaction).hex():
                found.append(
                    "the node reads our transaction differently, so signatures would fail"
                )
            fee, balance = operation["fee"]["amount"], self.node.balance(
                registrar["id"]
            )
            if balance < fee:
                found.append("the registrar cannot pay for one account")
        except chain.ChainError as error:
            return {}, [f"the BitShares node can't be reached: {error}"]
        return {
            "registrar": registrar["name"],
            "fee": f"{fee / UNIT} BTS",
            "balance": f"{balance / UNIT} BTS",
        }, found

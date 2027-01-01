"""The faucet's rules: which names it gives out, to whom, and when it spends money."""
import hashlib
import hmac
import ipaddress
import logging
import time
from datetime import timedelta

from . import chain, names
from .store import LimitReached

log = logging.getLogger("faucet")
UNIT = 100_000  # BTS has five decimals
LIFETIME = 30  # seconds the network has to accept a registration
PATIENCE = 90  # seconds to spend sending a registration and finding out what became of it
KEYS = ("owner_key", "active_key", "memo_key")


class Refused(Exception):
    """A plain-language reason to show the visitor."""

    def __init__(self, reason, status=400):
        super().__init__(reason)
        self.status = status


class Faucet:
    def __init__(self, config, node, store, signer=None, clock=time.time, sleep=time.sleep):
        if config.mode == "live" and signer is None:
            raise ValueError("live mode needs a signer")
        self.config, self.node, self.store = config, node, store
        self.signer, self.clock, self.sleep = signer, clock, sleep
        self._registrar = self._referrer = None

    # ---- names ----

    def offer(self, address):
        """Three free names, and the note that lets the visitor register one of them."""
        now = self.clock()
        self._within_limit(self.store.count_offer, self._client(address, int(now // 3600)), int(now // 3600),
                           self.config.offers_per_network_per_hour)
        found = {}
        for _ in range(40):
            name = names.random_name()
            pair = names.word_pair(name)
            if pair not in found and self._is_free(pair):
                found[pair] = name
            if len(found) == 3:
                expires = now + self.config.offer_minutes * 60
                choice = list(found.values())
                return {"names": choice, "expires_in": self.config.offer_minutes * 60,
                        "offer": names.make_offer(self.store.secret, choice, expires)}
        raise Refused("No free names were found. Please try again.", 503)

    def _is_free(self, pair):
        # each pair of words is used once, so no two free names differ only in their number
        return not self.store.pair_used(pair) and not self.node.name_starts(pair + "-")

    # ---- accounts ----

    def register(self, account, address):
        name, keys = self._checked(account)
        offer = names.read_offer(self.store.secret, account.get("offer"), self.clock())
        if offer is None or name not in offer["names"]:
            raise Refused("Please choose one of the names this faucet offered you. Offers last "
                          f"{self.config.offer_minutes} minutes.")
        pair = names.word_pair(name)
        if not self._is_free(pair):
            raise Refused("That name has just been taken. Please ask for new names.", 409)

        operation = self._operation(name, keys)
        if self.config.mode == "preview":
            return {"error": {"base": ["This faucet is being tested, so no account was created."]},
                    "preview": {"transaction": chain.transaction(operation, self._head(), LIFETIME),
                                "fee": operation["fee"]["amount"] / UNIT}}

        day = int(self.clock() // 86400)
        self._within_limit(self.store.reserve, name, pair, offer["id"], self._client(address, day), day,
                           self.config.accounts_per_network_per_day, self.config.accounts_per_day,
                           self.config.accounts_in_total)
        try:
            transaction = self._signed(operation)
        except Exception:
            self.store.release(name)  # nothing was sent
            raise
        fee = operation["fee"]["amount"]
        outcome = self._send(transaction, name, keys)
        if outcome == "failed":
            self.store.release(name)
            raise Refused("The network did not accept the registration. Please try again.", 502)
        self.store.settle(name, outcome, fee)
        log.info("%s: %s, fee %s BTS", outcome, name, fee / UNIT)
        if outcome == "unknown":
            raise Refused(f"The network did not confirm in time. Look up {name} before trying again: "
                          "it may have been created.", 504)
        return {"account": {"name": name, **keys}}

    def _checked(self, account):
        if not isinstance(account, dict):
            raise Refused("The request has no account in it.")
        name = account.get("name")
        if not isinstance(name, str) or names.word_pair(name) is None:
            raise Refused("Free accounts use a name offered by this faucet, such as maple-river-42.")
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
        operation = chain.account_create(name, *(keys[field] for field in KEYS), registrar["id"], referrer["id"],
                                         round(self.config.referrer_percent * 100))
        operation["fee"]["amount"] = fee = self.node.fee(operation)
        if not 0 <= fee <= self.config.max_fee * UNIT:
            log.error("fee of %s BTS is over max_fee", fee / UNIT)
            raise Refused("Registration costs more than this faucet allows right now.", 503)
        return operation

    def _payers(self):
        if self._registrar is None:
            registrar = self.node.account(self.config.registrar)
            referrer = self.node.account(self.config.referrer) if self.config.referrer else registrar
            if not registrar or not referrer:
                raise chain.ChainError("the registrar or referrer account does not exist")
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
            signature = self.signer.sign(self.node.chain_id, chain.serialize(transaction))
            if signature:
                return {**transaction, "signatures": [signature]}
        raise chain.ChainError("no usable signature")

    def _send(self, transaction, name, keys):
        """'created', 'failed' or 'unknown'. Trusts what is on the chain, not the node's reply."""
        refused, give_up = False, self.clock() + PATIENCE
        try:
            self.node.broadcast(transaction)
        except chain.NodeRefused as error:
            log.warning("node refused %s: %s", name, error)
            refused = True
        except chain.ChainError as error:
            log.warning("no clear answer while sending %s: %s", name, error)
        expired = chain.parse_time(transaction["expiration"]) + timedelta(seconds=6)  # two blocks to be sure
        for _ in range(40):
            began = self.clock()
            try:
                # ask the time first: once it has run out, an account that is still missing will never appear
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
            now = self.clock()
            if now + (now - began) > give_up:  # slow nodes: another look could outlast the web server's patience
                break
        return "unknown"

    # ---- limits ----

    def _client(self, address, period):
        """A stand-in for the visitor's network that can't be turned back into it without our secret."""
        try:
            ip = ipaddress.ip_address(address)
            ip = getattr(ip, "ipv4_mapped", None) or ip
            network = ipaddress.ip_network((ip, 32 if ip.version == 4 else 64), strict=False)
        except ValueError:
            network = "unknown"
        return hmac.new(self.store.secret, f"client:{period}:{network}".encode(), hashlib.sha256).hexdigest()[:24]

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
            return self._look(found), found
        except (chain.ChainError, Refused) as error:  # no answer, a missing account, or a fee over max_fee
            return {}, [*found, f"the check could not finish: {error}"]

    def _look(self, found):
        registrar, referrer = self._payers()
        for account in (registrar, referrer):
            if account["lifetime_referrer"] != account["id"]:
                found.append(f"{account['name']} is not a lifetime member")
        if self.signer:
            active = registrar["active"]
            weight = dict(map(tuple, active["key_auths"])).get(self.signer.public_key, 0)
            if weight < active["weight_threshold"]:
                found.append("key_file is not an active key that can sign alone for the registrar")
        sample = "BTS6MRyAjQq8ud7hVNYcfnVPJqcVpscN5So8BhtHuGYqET5GDW5CV"
        operation = self._operation("maple-river-42", dict.fromkeys(KEYS, sample))
        transaction = chain.transaction(operation, self._head(), LIFETIME)
        if self.node.hex_of(transaction) != chain.serialize(transaction).hex():
            found.append("the node reads our transaction differently, so signatures would fail")
        fee, balance = operation["fee"]["amount"], self.node.balance(registrar["id"])
        if balance < fee:
            found.append("the registrar cannot pay for one account")
        return {"registrar": registrar["name"], "fee": f"{fee / UNIT} BTS", "balance": f"{balance / UNIT} BTS"}

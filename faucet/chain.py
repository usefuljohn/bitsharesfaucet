"""Talks to BitShares nodes, and builds the account_create transaction."""

import hashlib
import json
import struct
import urllib.request
from datetime import UTC, datetime, timedelta

MAINNET = "4018d7844c78f6a6c41c6a552b898022310fc5dec06da467ee7905a8dad512c8"
PREFIX = "BTS"
CORE = "1.3.0"
ACCOUNT_CREATE = 5
VOTES_FOR_ITSELF = (
    "1.2.5"  # the chain's "no proxy" account: the newcomer keeps their own vote
)
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
P = 2**256 - 2**32 - 977  # the secp256k1 field


class ChainError(Exception):
    """No node gave a usable answer, so the outcome is not known."""


class NodeRefused(ChainError):
    """A node answered, and the answer was no."""


# ---- keys -------------------------------------------------------------------


def b58decode(text):
    """Decode a Base58Check string into bytes."""
    number = 0
    for char in text:
        digit = B58.find(char)
        if digit < 0:
            raise ValueError("not base58")
        number = number * 58 + digit
    zeros = len(text) - len(text.lstrip("1"))
    return bytes(zeros) + number.to_bytes((number.bit_length() + 7) // 8, "big")


def b58encode(data):
    """Encode bytes into a Base58Check string."""
    number, out = int.from_bytes(data, "big"), ""
    while number:
        number, digit = divmod(number, 58)
        out = B58[digit] + out
    return "1" * (len(data) - len(data.lstrip(b"\0"))) + out


def public_key_bytes(text):
    """The 33 bytes of a BTS… public key.

    Raises ValueError unless it is a real point on the curve.
    """
    if not isinstance(text, str) or not text.startswith(PREFIX) or len(text) > 60:
        raise ValueError("not a BTS public key")
    raw = b58decode(text[len(PREFIX) :])
    key, checksum = raw[:-4], raw[-4:]
    if len(key) != 33 or key[0] not in (2, 3):
        raise ValueError("not a BTS public key")
    if hashlib.new("ripemd160", key).digest()[:4] != checksum:
        raise ValueError("mistyped public key")
    x = int.from_bytes(key[1:], "big")
    if x >= P or pow((x**3 + 7) % P, (P - 1) // 2, P) != 1:
        raise ValueError("not a point on the curve")
    return key


def public_key_text(key):
    """Encode a 33-byte public key into a BTS… text address."""
    return PREFIX + b58encode(key + hashlib.new("ripemd160", key).digest()[:4])


# ---- transaction ------------------------------------------------------------


def account_create(name, owner, active, memo, registrar, referrer, referrer_percent=0):
    """Build an account_create operation for the given name and keys."""

    def only(key):
        return {
            "weight_threshold": 1,
            "account_auths": [],
            "key_auths": [[key, 1]],
            "address_auths": [],
        }

    return {
        "fee": {"amount": 0, "asset_id": CORE},
        "registrar": registrar,
        "referrer": referrer,
        "referrer_percent": referrer_percent,
        "name": name,
        "owner": only(owner),
        "active": only(active),
        "options": {
            "memo_key": memo,
            "voting_account": VOTES_FOR_ITSELF,
            "num_witness": 0,
            "num_committee": 0,
            "votes": [],
            "extensions": [],
        },
        "extensions": {},
    }


def transaction(op, head, seconds):
    """An unsigned transaction that the chain stops accepting `seconds` after the head block."""
    return {
        "ref_block_num": head["head_block_number"] & 0xFFFF,
        "ref_block_prefix": struct.unpack(
            "<I", bytes.fromhex(head["head_block_id"])[4:8]
        )[0],
        "expiration": (parse_time(head["time"]) + timedelta(seconds=seconds)).strftime(
            "%Y-%m-%dT%H:%M:%S"
        ),
        "operations": [[ACCOUNT_CREATE, op]],
        "extensions": [],
        "signatures": [],
    }


def parse_time(text):
    """Parse a chain timestamp string into a UTC datetime."""
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=UTC)


def varint(number):
    """Encode an integer as a variable-length byte sequence."""
    out = bytearray()
    while number > 0x7F:
        out.append(number & 0x7F | 0x80)
        number >>= 7
    return bytes(out) + bytes([number])


def object_id(text):
    """Encode a Graphene object id string into a varint byte sequence."""
    return varint(int(text.split(".")[2]))


def serialize(tx):
    """The exact bytes that get signed. Handles only what transaction() above makes."""
    [[number, op]] = tx["operations"]
    if number != ACCOUNT_CREATE:
        raise ValueError("this faucet only creates accounts")

    def authority(auth):
        [[key, weight]] = auth["key_auths"]
        return (
            struct.pack("<I", auth["weight_threshold"])
            + varint(0)
            + varint(1)
            + public_key_bytes(key)
            + struct.pack("<H", weight)
            + varint(0)
        )

    name, options = op["name"].encode("ascii"), op["options"]
    return b"".join(
        [
            struct.pack(
                "<HII",
                tx["ref_block_num"],
                tx["ref_block_prefix"],
                int(parse_time(tx["expiration"]).timestamp()),
            ),
            varint(1),
            varint(number),
            struct.pack("<q", op["fee"]["amount"]),
            object_id(op["fee"]["asset_id"]),
            object_id(op["registrar"]),
            object_id(op["referrer"]),
            struct.pack("<H", op["referrer_percent"]),
            varint(len(name)),
            name,
            authority(op["owner"]),
            authority(op["active"]),
            public_key_bytes(options["memo_key"]),
            object_id(options["voting_account"]),
            struct.pack("<HH", options["num_witness"], options["num_committee"]),
            varint(0),
            varint(0),  # no votes, no option extensions
            varint(0),  # no operation extensions
            varint(0),  # no transaction extensions
        ]
    )


# ---- nodes ------------------------------------------------------------------


class Node:
    """The first of several public nodes that answers and is on the right chain."""

    def __init__(self, urls, chain_id=MAINNET, timeout=8):
        """Try each node URL until one answers on the right chain."""
        self.urls, self.chain_id, self.timeout, self.checked = (
            list(urls),
            chain_id,
            timeout,
            set(),
        )

    def _post(self, url, api, method, params):
        """POST a JSON-RPC call to one node URL."""
        body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "call",
                "params": [api, method, params],
            }
        )
        request = urllib.request.Request(
            url,
            body.encode(),
            {"Content-Type": "application/json", "User-Agent": "bitshares-faucet"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as reply:
            answer = json.loads(reply.read(4_000_000))
        if not isinstance(answer, dict) or not (
            "result" in answer or "error" in answer
        ):
            raise ValueError("unexpected reply")
        return answer

    def call(self, api, method, params):
        """Run a JSON-RPC method across nodes, returning the first usable result."""
        problem, asked = "no nodes are set", False
        for url in self.urls:
            try:
                if url not in self.checked:
                    if (
                        self._post(url, "database", "get_chain_id", []).get("result")
                        != self.chain_id
                    ):
                        problem = f"{url} is on another chain"
                        continue
                    self.checked.add(url)
                before, asked = asked, True
                answer = self._post(url, api, method, params)
            except (OSError, ValueError) as error:
                problem = f"{url}: {error}"
                continue
            if "error" in answer:
                reason = str((answer["error"] or {}).get("message", "refused"))[:300]
                # if an earlier node was asked and went quiet, it may have done what this one
                # refuses to repeat
                raise (
                    ChainError(f"no reply, then: {reason}")
                    if before
                    else NodeRefused(reason)
                )
            return answer["result"]
        raise ChainError(problem)

    def account(self, name):
        """Look up an account by name."""
        return self.call("database", "get_account_by_name", [name])

    def head(self):
        """Return the dynamic global properties (head block info)."""
        return self.call("database", "get_dynamic_global_properties", [])

    def name_starts(self, prefix):
        """Whether any account's name starts with `prefix`."""
        found = self.call("database", "lookup_accounts", [prefix, 1])
        return bool(found) and found[0][0].startswith(prefix)

    def fee(self, op):
        """Query the network fee for an account_create operation."""
        [fee] = self.call(
            "database", "get_required_fees", [[[ACCOUNT_CREATE, op]], CORE]
        )
        if fee["asset_id"] != CORE:
            raise ChainError("the node quoted the fee in another asset")
        return int(fee["amount"])

    def balance(self, account_id):
        """Return the core asset balance of an account."""
        [core] = self.call("database", "get_account_balances", [account_id, [CORE]])
        return int(core["amount"])

    def hex_of(self, tx):
        """Return the hex of a transaction without signatures."""
        return self.call("database", "get_transaction_hex_without_sig", [tx])

    def broadcast(self, tx):
        """Broadcast a signed transaction to the network."""
        self.call("network_broadcast", "broadcast_transaction", [tx])

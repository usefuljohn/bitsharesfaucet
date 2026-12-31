"""Free names: 24-character random strings or wordlist-based names (basic-fee)."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import string
from pathlib import Path

# BitShares account name rules: start with letter, then lowercase alnum/dash/dot, 3-63 chars
# No consecutive dashes, no leading/trailing dashes
NAME_RE = re.compile(r"^[a-z][a-z0-9.-]{2,62}$")
# Additional validation: no leading/trailing dash, no consecutive dashes
NAME_VALID_RE = re.compile(r"^[a-z][a-z0-9.]*[a-z0-9]$")
# Basic fee: contains digit or dash, or has no vowels
BASIC_FEE_RE = re.compile(r"[0-9-]|^[^aeiouy]+$")

LETTERS = string.ascii_lowercase
DIGITS = string.digits
ALPHABET = LETTERS + DIGITS  # a-z, 0-9
NAME_LENGTH = 24

HERE = Path(__file__).parent


def _words(filename):
    lines = (HERE / filename).read_text("ascii").split("\n")
    return [line for line in lines if line and not line.startswith("#")]


FIRST, SECOND = _words("words_first.txt"), _words("words_second.txt")
DIGITS_WL = "23456789"
SHAPE = re.compile(r"([a-z]+-[a-z]+)-[2-9]{2}")


# ---- random scheme (24-char alnum) ----


def random_name():
    """Generate a 24-char random name with a leading letter and at least one digit."""
    rest = [secrets.choice(ALPHABET) for _ in range(NAME_LENGTH - 2)]
    rest.append(secrets.choice(DIGITS))
    secrets.SystemRandom().shuffle(rest)
    return secrets.choice(LETTERS) + "".join(rest)


# ---- wordlist scheme (maple-river-42) ----


def wordlist_name():
    """Generate a wordlist-based name like maple-river-42."""
    return "-".join(
        [
            secrets.choice(FIRST),
            secrets.choice(SECOND),
            secrets.choice(DIGITS_WL) + secrets.choice(DIGITS_WL),
        ]
    )


def is_basic_fee(name):
    """The chain's own rule: a digit, a dash or no vowels makes a name cheap."""
    return bool(BASIC_FEE_RE.search(name))


def random_name_for_scheme(scheme):
    """Return a random name for the given scheme."""
    if scheme == "wordlist":
        return wordlist_name()
    return random_name()


def word_pair_for_scheme(name, scheme):
    """Validate and extract word pair for the given scheme."""
    if scheme == "wordlist":
        match = SHAPE.fullmatch(name)
        if not match:
            return None
        first, second = match[1].split("-")
        return match[1] if first in FIRST and second in SECOND else None
    # random scheme
    if (
        len(name) == NAME_LENGTH
        and NAME_RE.fullmatch(name)
        and NAME_VALID_RE.fullmatch(name)
        and BASIC_FEE_RE.search(name)
    ):
        return name
    return None


# ---- offers: a note signed by the faucet saying which names it gave out, and until when ----


def _seal(secret, body):
    return hmac.new(secret, b"offer:" + body, hashlib.sha256).digest()


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_offer(secret, names, expires, pow_challenge=None, issued=None):
    """Create a signed offer. pow_challenge is optional dict with 'cpu' and/or 'ram' keys.
    issued is optional timestamp when the offer was created (for min_offer_age_seconds).
    """
    payload = {"id": secrets.token_hex(8), "names": names, "expires": int(expires)}
    if issued is not None:
        payload["issued"] = int(issued)
    if pow_challenge:
        payload["pow"] = pow_challenge
    body = json.dumps(payload).encode()
    return _b64(body) + "." + _b64(_seal(secret, body))


def read_offer(secret, text, now):
    """What the offer says, or None if the faucet did not write it or it has run out."""
    try:
        body, seal = (_unb64(part) for part in text.split("."))
    except (AttributeError, ValueError):
        return None
    if not hmac.compare_digest(seal, _seal(secret, body)):
        return None
    offer = json.loads(body)
    return offer if offer["expires"] > now else None

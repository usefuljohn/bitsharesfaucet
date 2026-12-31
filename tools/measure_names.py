"""Counts how many known scam names each naming rule would have let through.

Usage: python3 -m tools.measure_names scamAccounts.js
The list is app/lib/common/scamAccounts.js in github.com/bitshares/bitshares-ui
"""

import re
import sys

from faucet.names import is_basic_fee

# the word list shipped as an example with an existing faucet (technologiespro/xbts-faucet)
BLOCKED = ("bts", "binance", "poloni", "huobi", "coinex", "bitshares", "deposit")


def main(path):
    with open(path, encoding="utf8") as file:
        quoted = set(re.findall(r'"([^"]+)"', file.read()))
    scams = {name for name in quoted if re.fullmatch(r"[a-z][a-z0-9.-]{2,62}", name)}
    cheap = {name for name in scams if is_basic_fee(name)}
    passed = {name for name in cheap if not any(word in name for word in BLOCKED)}
    print(f"{len(scams):5} names on the scam list")
    print(
        f"{len(cheap):5} get past 'basic-fee names only' ({len(cheap) / len(scams):.0%})"
    )
    print(
        f"{len(passed):5} also get past a list of blocked words ({len(passed) / len(cheap):.0%} of those)"
    )
    print("This faucet assigns random 24-char names; scam names cannot match.")


if __name__ == "__main__":
    main(sys.argv[1])

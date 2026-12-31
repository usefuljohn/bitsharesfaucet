# Proposal: assigned names for free BitShares accounts

**Status:** draft for comment

## The problem

A faucet pays to register a newcomer's first account. Most faucets let the newcomer choose any "basic-fee" name, meaning one with a digit, a dash or no vowels. That is also what an impersonator needs: `some-exchange-deposit` is a basic-fee name.

The BitShares wallet ships a list of known scam accounts. We ran the usual faucet rules against the 3,210 names on it:

| Rule | Scam names it lets through |
|---|---|
| Basic-fee names only | 2,427 (76%) |
| Basic-fee names only, plus a list of blocked words | 1,358 (42%) |
| Names assigned by the faucet | 0 |

The list doesn't say how each account was registered, so this shows what the rules would allow, not what faucets have done. To repeat the count, run `tools/measure_names.py`.

## The proposal

**The faucet offers three random names and the newcomer picks one.** Two naming schemes are supported:

### Scheme 1: random (default)
24-character random strings containing lowercase letters and digits, with at least one digit, such as `v4g0w5fqojx1b25t2p3mnr6h`.

1. **Easy to check.** Names are exactly 24 characters, lowercase letters and digits, starting with a letter, ending with a letter or digit.
2. **Each name is used once.** The faucet never gives out the same name twice.
3. **No implied trust.** Names contain no words about money, support, or exchange brands.
4. **Offers expire** after 30 minutes, and each one can register one account.

### Scheme 2: wordlist
Two everyday words and a number, such as `maple-river-42`.

1. **Easy to check.** Any two words in the same list differ by at least two letters. The numbers never use 0 or 1, which look like o and l.
2. **Each pair of words is used once.** If `maple-river-42` exists, the faucet never gives out `maple-river-43`. The current lists allow 23,881 accounts.
3. **No implied trust.** The lists leave out words about money or support, and coin and exchange brands.
4. **Offers expire** after 30 minutes, and each one can register one account.

**Anyone who wants a particular name can still have it** by paying for it through any lifetime member. On 30 December 2026 the network charged about 4.90 BTS for a basic-fee name and about 241.37 BTS for any other.

## What this doesn't solve

- Scammers can pay for a name, or use a faucet with looser rules. This only stops free impersonation.
- A scammer can still get a free account with a random name.
- Account names are permanent. A newcomer who dislikes theirs needs a second account.

## What wallets would need to change

Accounts that log in with a password build their keys from the account name. The wallet must therefore ask the faucet for names **before** it creates the keys. The registration request then stays the same, with one extra field: the offer.

## Questions for comment

1. Are 24-character random names easy enough to read, say and type, including for people who don't read English?
2. Is three names the right choice, or should people be able to ask for more?
3. Should free names share a visible mark, such as a common ending, so others can tell they were free?
4. How should a faucet slow down bots without sending visitors to a third-party captcha?
5. Would other faucet operators adopt the same rule and share one name policy?

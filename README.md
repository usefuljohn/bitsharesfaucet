# BitShares account faucet

Registers a newcomer's first BitShares account, using a name the faucet picks. Two naming schemes are supported:

- **random** (default): 24-character lowercase alphanumeric, e.g., `v4g0w5fqojx1b25t2p3mnr6h`
- **wordlist**: two words + number, e.g., `maple-river-42`

The reasons are in [NAMING-PROPOSAL.md](NAMING-PROPOSAL.md).

**Status: draft.** It has never created a real account. It starts in preview mode, which shows the transaction it would send and never signs or sends anything.

## Try it

You need Python 3.11 or newer and nothing else.

```
cp config.example.toml config.toml      # then set registrar to a lifetime member account
python3 -m unittest                     # tests, no internet needed
python3 -m faucet check                 # looks at your settings and the chain, changes nothing
python3 -m faucet serve                 # http://127.0.0.1:8098, this computer only
```

## How a wallet uses it

1. `POST /api/v1/names` returns three names and an offer:
   ```json
   {"names": ["maple-river-42", "amber-heron-57", "quiet-meadow-83"], "offer": "…", "expires_in": 1800}
   ```
   With `naming_scheme = "wordlist"`:
   ```json
   {"names": ["maple-river-42", "amber-heron-57", "quiet-meadow-83"], "offer": "…", "expires": 1798640000}
   ```
2. The visitor picks a name. The wallet creates the keys and keeps the private ones to itself.
3. `POST /api/v1/accounts` registers the account:
   ```json
   {"account": {"name": "v4g0w5fqojx1b25t2p3mnr6h", "owner_key": "BTS…", "active_key": "BTS…", "memo_key": "BTS…", "offer": "…"}}
   ```

Apart from `offer`, step 3 is the request bitshares-ui already sends. Errors look like `{"error": {"base": ["reason"]}}`, which it already understands. Preview mode also answers with an error, so a wallet never tells someone they have an account when they don't.

Every request to `/api/` must include an `Origin` header matching an entry in `wallet_origins`; requests without one get `403 Forbidden`. The root `/` info endpoint stays public.

## Spam defenses

The faucet layers defenses from cheapest to most expensive. Cheap checks reject bots and typos immediately; expensive checks (Proof of Work) run last so humans only solve a challenge once everything else has passed.

- **Honeypot fields** (`honeypot_fields`): field names that, if present in a registration request, mark it as a bot. Real wallets never send these, so this costs humans nothing. Enabled by default (`["website", "url"]`).
- **Minimum offer age** (`min_offer_age_seconds`): humans need seconds to read names and copy keys; bots register instantly. A short delay stops instant bots without annoying a person. Defaults to 5 seconds.
- **Raw API request rate limiting** (`requests_per_network_per_hour`, `requests_per_network_per_day`): counts every `/api` hit per network at the door, before any business logic runs. Stops scanners and bots that hammer endpoints. Humans making a handful of requests are unaffected.
- **Failure-based blocking** (`max_refusals_per_hour`): a network that keeps getting refusals (bad keys, forged offers, bad Proof of Work) is blocked for the rest of the hour. Typoing a key once or twice is fine; hammering malformed requests is not.
- **Proof of Work** (`pow_cpu`, `pow_ram_kib`, `pow_ram_iterations`): optional CPU hashcash and RAM memory-hard challenges. Raises the cost of automated requests but also makes humans wait and drains mobile battery. Disabled by default; enable only under active abuse.
- **Browser fingerprinting** (`fingerprint_enabled`, `fingerprint_per_hour`, `fingerprint_per_day`): hashes headers to identify clients beyond IP. Useful for browser-based wallets; less useful for desktop/mobile apps that don't send consistent headers. Disabled by default.
- **Per-network and global limits** (`accounts_per_network_*`, `accounts_per_day`, `accounts_in_total`): enforced inside SQLite transactions so simultaneous requests can't both take the last free slot.

## Going live

1. Use a lifetime member account that holds only a small balance. Its active key will be on the server.
2. Install `coincurve` 21.0.0, which does the signing. Use Python 3.11 to 3.13 for this: there is no ready-made build for 3.14 yet.
3. Put the active private key in a file only the faucet's user can read (`chmod 600`), and set `key_file`.
4. Set `mode = "live"` and leave `accounts_in_total = 1`. Register one account and confirm it on the chain before raising the limit.
5. Run `faucet.wsgi:application` in a production web server, with `FAUCET_CONFIG` pointing to your settings. Put HTTPS in front of it, for example with nginx.

### nginx proxy and rate limiting

The faucet enforces its own per-network limits in SQLite. nginx adds a cheap first layer that rejects floods before they reach Python. Add the two `limit_req_zone` lines inside nginx's `http {}` block, then use the server below:

```nginx
# in the http {} block
limit_req_zone $binary_remote_addr zone=faucet_names:10m rate=10r/m;
limit_req_zone $binary_remote_addr zone=faucet_accounts:10m rate=5r/m;

server {
    listen 443 ssl;
    server_name faucet.example.com;
    # ssl_certificate and ssl_certificate_key go here.

    location = /api/v1/names {
        limit_req zone=faucet_names burst=5 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8098;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }

    location = /api/v1/accounts {
        limit_req zone=faucet_accounts burst=2 nodelay;
        limit_req_status 429;
        proxy_pass http://127.0.0.1:8098;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }
}
```

The rates above are examples; tune them to your wallet traffic. The `burst` values let short legitimate bursts through. Keep the app's own limits in `config.toml` below the nginx rates so the app still knows which network used its quota.

If nginx sits behind another proxy or CDN, configure nginx's `real_ip` module (`set_real_ip_from` and `real_ip_header`) so `$binary_remote_addr` is the visitor's address rather than the proxy's. Add only your own proxy addresses to `trusted_proxies` in `config.toml`; the default `["127.0.0.1"]` works when nginx runs on the same host.

A live faucet refuses to start if the key doesn't match, the registrar isn't a lifetime member or can't pay, or a node reads its transactions differently.

## How it protects your money

- Every registration takes its place under the limits before anything is sent, even when many arrive at once.
- It never pays more than `max_fee` for one account.
- If the network doesn't answer, it looks for the account on the chain rather than guessing. An unclear result still counts towards the limits.
- Per-network hourly and daily caps and a global total cap are enforced inside SQLite transactions.
- API requests from other origins are refused with `403`.

## Privacy

- New accounts keep their own vote. It isn't handed to the faucet.
- The faucet never stores or logs a visitor's IP address. It keeps a scrambled stand-in to count accounts, and clears it once a registration on a later day goes through. Your web server may keep its own logs.

## Known gaps

- Someone with many IP addresses can use up the day's free accounts. That costs you at most `accounts_per_day` fees.
- People who share an address, such as on mobile networks, share its limit.
- The faucet doesn't sell names.

## Proof of Work (optional)

Two optional Proof-of-Work challenges can be enabled in `config.toml` to raise the cost of automated requests. Both default to 0 (disabled).

| Setting | Description | Recommended |
|---------|-------------|-------------|
| `pow_cpu` | Hashcash-style CPU work. Number of leading zero bits required in SHA256(challenge + nonce). Each bit doubles the work. `20` ≈ 1 million hashes. | `0` (off) or `18-22` |
| `pow_ram_kib` | Memory-hard work. Memory in KiB to allocate and process. `1024` = 1 MiB. | `0` (off) or `512-2048` |
| `pow_ram_iterations` | Passes over the memory buffer. More iterations = more CPU time for same memory. | `1-4` |

When enabled, the `/api/v1/names` response includes a `pow` object with the challenge(s). The wallet must solve it and include the solution in the `/api/v1/accounts` request under the `pow` key.

Example `pow_cpu = 20` response:
```json
{
  "names": ["v4g0w5fqojx1b25t2p3mnr6h", ...],
  "offer": "...",
  "expires": 1798640000,
  "pow": {
    "cpu": {"challenge": "cG93OmNwdT...", "difficulty": 20}
  }
}
```

Example registration request with solution:
```json
{
  "account": {
    "name": "v4g0w5fqojx1b25t2p3mnr6h",
    "owner_key": "BTS...",
    "active_key": "BTS...",
    "memo_key": "BTS...",
    "offer": "...",
    "pow": {"cpu": 123456789}
  }
}
```

For RAM PoW the solution is a hex-encoded proof: `"pow": {"ram": "a1b2c3..."}`.

Both challenges are bound to the visitor's network (same `/32` or `/64` as the rate limits) and expire after 1 hour.

## Files

| | |
|---|---|
| `faucet/names.py` | Makes and recognises names and offers (both schemes) |
| `faucet/service.py` | The rules and the registration itself |
| `faucet/chain.py` | Builds the transaction and talks to nodes |
| `faucet/signer.py` | Signs; only loaded in live mode |
| `faucet/store.py` | Limits and records, in one SQLite file |
| `faucet/web.py` | The web requests and origin binding |
| `faucet/pow.py` | Proof of Work: CPU (hashcash) and RAM (memory-hard) |
| `faucet/words_first.txt` | First word list (wordlist scheme) |
| `faucet/words_second.txt` | Second word list (wordlist scheme) |
| `tools/build_words.py` | Rebuilds the word lists |
| `tools/measure_names.py` | Counts known scam names each naming rule would allow |

Earlier faucets that this one learned from: [bitshares/tapin](https://github.com/bitshares/tapin) and [technologiespro/xbts-faucet](https://github.com/technologiespro/xbts-faucet). No code was copied from either.

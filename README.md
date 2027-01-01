# BitShares account faucet

Registers a newcomer's first BitShares account, using a readable name the faucet picks, such as `maple-river-42`. The reasons are in [NAMING-PROPOSAL.md](NAMING-PROPOSAL.md).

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
2. The visitor picks a name. The wallet creates the keys and keeps the private ones to itself.
3. `POST /api/v1/accounts` registers the account:
   ```json
   {"account": {"name": "maple-river-42", "owner_key": "BTS…", "active_key": "BTS…", "memo_key": "BTS…", "offer": "…"}}
   ```

Apart from `offer`, step 3 is the request bitshares-ui already sends. Errors look like `{"error": {"base": ["reason"]}}`, which it already understands. Preview mode also answers with an error, so a wallet never tells someone they have an account when they don't.

## Going live

1. Use a lifetime member account that holds only a small balance. Its active key will be on the server.
2. Install `coincurve` 21.0.0, which does the signing. Use Python 3.11 to 3.13 for this: there is no ready-made build for 3.14 yet.
3. Put the active private key in a file only the faucet's user can read (`chmod 600`), and set `key_file`.
4. Set `mode = "live"` and leave `accounts_in_total = 1`. Register one account and confirm it on the chain before raising the limit.
5. Run `faucet.wsgi:application` in a production web server, with `FAUCET_CONFIG` pointing to your settings. Put HTTPS in front of it, for example with nginx:
   ```
   # in the http block
   limit_req_zone $binary_remote_addr zone=faucet:10m rate=30r/m;

   # in the server block
   location /api/ {
       limit_req zone=faucet burst=20 nodelay;
       limit_req_status 429;
       proxy_pass http://127.0.0.1:8098;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       proxy_read_timeout 180s;
   }
   ```
   The `limit_req` lines turn away floods before they reach the faucet. Keep the burst generous: a browser sends two requests to register one account, and can't read nginx's reply when it is turned away. If nginx is behind a CDN, set up its `real_ip` module first, or all visitors will share one limit.

A live faucet refuses to start if the key doesn't match, the registrar isn't a lifetime member or can't pay, or a node reads its transactions differently.

## How it protects your money

- Every registration takes its place under the limits before anything is sent, even when many arrive at once.
- It never pays more than `max_fee` for one account.
- If the network doesn't answer, it looks for the account on the chain rather than guessing. An unclear result still counts towards the limits.

## Privacy

- New accounts keep their own vote. It isn't handed to the faucet.
- The faucet never stores or logs a visitor's IP address. It keeps a scrambled stand-in to count accounts, and clears it once a registration on a later day goes through. Your web server may keep its own logs.

## Known gaps

- Someone with many IP addresses can use up the day's free accounts. That costs you at most `accounts_per_day` fees.
- People who share an address, such as on mobile networks, share its limit.
- The faucet doesn't sell names.

## Files

| | |
|---|---|
| `faucet/names.py` | Makes and recognises names and offers |
| `faucet/service.py` | The rules and the registration itself |
| `faucet/chain.py` | Builds the transaction and talks to nodes |
| `faucet/signer.py` | Signs; only loaded in live mode |
| `faucet/store.py` | Limits and records, in one SQLite file |
| `faucet/web.py` | The web requests |
| `tools/build_words.py` | Rebuilds the word lists and holds the rules for them |

Earlier faucets that this one learned from: [bitshares/tapin](https://github.com/bitshares/tapin) and [technologiespro/xbts-faucet](https://github.com/technologiespro/xbts-faucet). No code was copied from either.

# AgentConnect audience demo

The static site keeps its existing GitHub Pages setup. `/projects/AgentConnect/animation/` serves a byte-for-byte copy of `Agent_Connect_Slides.html`. To update the route with a future deck, copy the replacement file to `projects/AgentConnect/animation/index.html` verbatim. The audience dashboard is at `/projects/AgentConnect/demo/` and the protected presenter interface is at `/projects/AgentConnect/demo/presenter/`.

## Start the presentation from this computer

From the website repository in WSL, run:

```sh
./agentconnect-demo/start-event.sh
```

Open the printed **Presenter** URL, sign in with the token in
`~/.local/state/agentconnect-audience/presenter.token`, and start a fresh
loan. Share the presenter-generated **audience invitation** with the room.
The tunnel serves both the frontend and the backend, so a new URL needs
no website republish. Keep the computer awake and connected until the demo
ends. If you relaunch the tunnel, share the new links printed by the
starter. Update the Pages frontend endpoint only if you want the
`sehi.li` demo route to use that new tunnel too.

Each phone gets CHF-D 2,000 by default. The event cap is CHF-D 400 per
investor, equivalent to 2% of Sarah's CHF 20,000 loan. Fifty full
contributions reach 100% with zero seed. Guests can invest less, so seed
the difference if you expect fewer than 50 full contributions. For example,
a labeled CHF-D 2,000 seed leaves CHF-D 18,000 for 45 full contributions.
Have everyone open the invitation before the purchase cue so their test
wallets can be funded in the background.

The phone shows the wallet first. **Search for matching loans** reveals
Sarah. Select her loan, check the token amount and loan share, and confirm.
Both views animate the confirmed contributions in the green progress bar
and shared blockchain feed. At 100%, the celebration opens as a dialog.

The starter uses the funded Sepolia deployment and private configuration
already in `~/.local/state/agentconnect-audience/`. Each session accepts
contributions for six hours. GitHub Pages serves the static frontend and
animation. The quick-tunnel link printed by the starter is the event link
base to use when hosting the backend from this computer.

## How funding works

- The presenter opens Sarah's loan on-chain, selects the target, per-wallet CHF-D allocation and optional on-chain seed, and distributes the link shown by the presenter view. The link carries a high-entropy invitation in a URL fragment, which the audience app removes from the address bar on arrival. Direct visitors can watch without claiming a wallet. Both views poll a cached confirmed ledger, animate new entries in the shared chain, and schedule the celebration from one timestamp published after funding is confirmed.
- The demo uses the existing `DemoDeposit` ERC-20 and `LoanMarketplace` escrow, subscription, and ERC-1155 issuance. The build stages the original sources, compiler settings, and OpenZeppelin 5.4.0 from `~/ubs-digital-assets`. The implementation inspected was at prototype revision `fae7ac9abef5ac5d32de92d81d0474fe1395bb8f`. The prototype's deployed market has custody, investor roles, and its own liquidity. Its public dashboard does not allow audience writes. The audience controller deploys fresh instances and leaves the prototype deployment and backend untouched.
- A browser-held random credential identifies one isolated smart wallet per session. On join the relayer deploys the wallet and mints its test cash in a confirmed provisioning transaction. The worker can provision up to ten wallets per transaction. The purchase remains disabled until the confirmed mint event reports the wallet’s real CHF-D balance. A separate purchase transaction transfers CHF-D into marketplace escrow and issues the participation tokens atomically. The confirmed purchase event records the ERC-20 and ERC-1155 balances read by the contract after settlement. The wallet and any unused test cash persist. There is one successful contribution per wallet and no withdrawal, transfer, secondary-trading or disbursement route. The AI match and Guardian Rail are labeled animations. The API and contracts independently enforce the actual subscription rules.
- The presenter can seed a loan using a dedicated wallet. Seed proceeds count toward confirmed funding and appear as a separate contribution in the ledger. The audience investor count excludes that wallet. Rotation opens a new loan ID and blocks old sessions from accepting further contributions. The old on-chain escrow and token history remain intact. A session accepts contributions for six hours.
- Audience requests have no ability to choose contracts, arbitrary calldata, token recipients or Ethereum amounts outside the agreed amount. There are 400 wallet slots per session, up to two attempts per wallet, and an on-chain cap on investor count, allocation and funding. The invitation is a bearer capability. Share it with the room when the session is ready. Shared links cannot distinguish different people or stop an invite holder from claiming multiple slots by clearing browser storage. The limits bound the cost of that behavior. The presenter token exists in server secrets and presenter tab memory.
- The backend uses a persistent SQLite nonce and signed-transaction journal. It reserves the funding amount before queuing a job, signs only to the demo contract, and journals signed data before broadcasting. An uncertain response gets checked by hash. Retries reuse the nonce and calldata, with limited fee replacement. The worker pipelines up to 12 outstanding transactions. Confirmed progress comes from the contract and indexed events at the same confirmed block. Confirmation defaults to two L2 blocks. This is an L2 demo confirmation threshold. Testnet state or sequencer outages may delay completion.

## Rehearse locally

Use Python 3.12, Foundry, and the prototype checkout with its pinned OpenZeppelin dependencies installed.

```sh
python -m pip install -r agentconnect-demo/requirements-test.txt
agentconnect-demo/build-contracts.sh --offline > /tmp/agentconnect-audience-artifact.json

AUDIENCE_TEST_CONTRACTS=1 agentconnect-demo/build-contracts.sh --offline -vv > /tmp/agentconnect-audience-artifact.json
python agentconnect-demo/test_service.py -v
node agentconnect-demo/test_ui.mjs
python agentconnect-demo/rehearse.py --artifact /tmp/agentconnect-audience-artifact.json
```

The HTTP rehearsal launches disposable Anvil and Uvicorn processes. It exercises live signed writes, 201 joins with on-chain minting, 200 funding transactions, a lost RPC response, delayed confirmations, duplicates, wallet persistence, an exact closing amount, ERC-20/ERC-1155 balances, and fresh-session isolation.

The browser rehearsal uses Playwright and runs against signed Anvil transactions or an approved Sepolia API. Run these in separate terminals on the same machine for Anvil:

```sh
python -m http.server 8000
python agentconnect-demo/rehearse.py --artifact /tmp/agentconnect-audience-artifact.json --serve --port 8088
```

Use the local presenter token at `http://localhost:8000/projects/AgentConnect/demo/presenter/`. For a two-phone rehearsal, use CHF 20,000 as target, CHF-D 100 per wallet and CHF-D 19,800 as labeled seed. The hosted presenter keeps Sarah's target fixed at CHF 20,000. Save the presenter token in a private file when using the browser script. Run `node agentconnect-demo/browser_rehearse.cjs` with Playwright installed, `AUDIENCE_TEST_PRESENTER_FILE` set to that file, and `AUDIENCE_TEST_BROWSER` set to `chromium` or `webkit`. For an approved hosted rehearsal, also set `AUDIENCE_TEST_URL=https://sehi.li/projects/AgentConnect/demo/`. This starts a fresh loan and submits two real purchases on the selected backend.

## Prepare the public deployment

1. Review the contract artifact and fund a **new, dedicated Arbitrum Sepolia relayer** from a test account. Reserve it for this service so no other process consumes its nonces. Keep its key in the hosting platform's secret store. The deployer can be a separate test wallet. Keep deployer credentials out of the service.
2. Obtain approval for the deployment broadcast. Build the artifact, use an Arbitrum Sepolia RPC, and specify a fee ceiling with `--max-eth`. This command prompts for the deployer key and writes a public manifest on success. If it reports a submitted hash but no receipt, check that hash before attempting another deployment.

   ```sh
   # Set AUDIENCE_RPC privately. The first command needs only public addresses.
   python agentconnect-demo/deploy.py --preflight-arbitrum-sepolia \
     --artifact /tmp/agentconnect-audience-artifact.json --deployer "$AUDIENCE_DEPLOYER_ADDRESS" \
     --relayer "$AUDIENCE_RELAYER_ADDRESS" --max-eth 0.01 --min-relayer-eth 0.02
   python agentconnect-demo/deploy.py --broadcast-arbitrum-sepolia \
     --artifact /tmp/agentconnect-audience-artifact.json \
     --manifest /tmp/agentconnect-audience-sepolia.json --relayer "$AUDIENCE_RELAYER_ADDRESS" --max-eth 0.01
   ```

3. Deploy a single backend instance with a persistent local disk (not ephemeral storage). The included Dockerfile uses UID 10001. Mount the two JSON files read-only and provision a writable state volume. Keep the service behind HTTPS. The included Nginx config assumes a host-local backend port and a TLS certificate for `agentconnect-api.sehi.li`. It allows bursts across a shared venue IP and limits request body size. Use a monitored Arbitrum Sepolia provider and protect the RPC URL if it contains a key.

   | Environment variable | Value |
   | --- | --- |
   | `AUDIENCE_RPC` | Arbitrum Sepolia RPC URL |
   | `AUDIENCE_DEPLOYMENT` | Mounted deployment manifest path |
   | `AUDIENCE_ARTIFACT` | Mounted build artifact path |
   | `AUDIENCE_DB` | `/state/audience.sqlite` in the container |
   | `AUDIENCE_RELAYER_KEY_FILE` | Read-only secret file with the dedicated relayer key, mode 0600 |
   | `AUDIENCE_ADMIN_TOKEN_FILE` | Read-only secret file with 32 random bytes in lowercase hex, mode 0600 |
   | `AUDIENCE_ORIGINS` | `https://sehi.li` |
   | `AUDIENCE_CONFIRMATIONS` | Optional. Defaults to two L2 blocks |
   | `AUDIENCE_GAS_CAP` | Optional. Defaults to 3,000,000 gas per transaction, including posting estimate |
   | `AUDIENCE_MAX_GWEI` | Optional. Defaults to 0.25 gwei, including fee replacement |

   From the backend directory, the equivalent bare command is `uvicorn service:application --factory --host 127.0.0.1 --port 8088 --workers 1 --no-access-log`. Back up SQLite using its backup API or with the service stopped. Preserve it across restarts. A stalled transaction can be recovered with the existing journal and signer. Check receipts, sponsor balance and pending nonces before changing fee ceilings. Never start a second instance against the same relayer, even with another database.

4. Publish the approved static files through the existing Pages process. If the API uses another hostname, update `demo/config.js` and the two demo pages' `connect-src` values. Check both route URLs and use the presenter view to open a rehearsal loan. Share the presenter-generated invitation only after its loan is confirmed.
5. Load-test the hosted API and rehearse the full flow on venue Wi-Fi. Keep HTTP traffic, chain quote, confirmation latency and relayer balance visible during the rehearsal. Open a fresh loan for the event after rehearsal transactions settle.

## Gas and verification

The 200-investor Foundry test used **57.35 million EVM gas** for the complete test, including 20 provisioning batches, 200 successful purchases, old and new loan creation, balance assertions and rejected calls. Use **60–65 million L2 execution gas** as an initial planning range for that flow. At 0.02 gwei it corresponds to **0.0012–0.0013 test ETH** before Arbitrum's parent-chain data posting and the contract deployment. This rate is an illustration.

After deployment and session opening, quote read-only against the actual network. Use ten unused wallet IDs to estimate one full provisioning batch. Quote a purchase using a different visitor wallet that already has confirmed test cash. Arbitrum's estimate includes parent-chain posting. Multiply the batch figure by 20 and the purchase figure by 200, add the loan-opening cost and headroom, then multiply by the current gas price. The runtime adds 25% to each estimate before signing. At the default ceilings, 220 transactions could cost up to 0.165 test ETH. Increase the preflight relayer budget to cover the measured rehearsal requirement. [Arbitrum gas estimation](https://docs.arbitrum.io/arbitrum-essentials/how-to-estimate-gas)

```sh
cast balance --ether --rpc-url "$AUDIENCE_RPC" "$AUDIENCE_RELAYER_ADDRESS"
cast gas-price --rpc-url "$AUDIENCE_RPC"
cast estimate --rpc-url "$AUDIENCE_RPC" --from "$AUDIENCE_RELAYER_ADDRESS" "$AUDIENCE_CONTRACT" \
  'provision(bytes32,bytes32[])' "$SESSION_ID" "$TEN_UNUSED_IDS_IN_ABI_ARRAY_SYNTAX"
cast estimate --rpc-url "$AUDIENCE_RPC" --from "$AUDIENCE_RELAYER_ADDRESS" "$AUDIENCE_CONTRACT" \
  'invest(bytes32,bytes32,uint32)' "$SESSION_ID" "$FUNDED_WALLET_ID" 100
```

The repository checks, Foundry EVM tests, in-process ASGI tests, JavaScript UI state test, signed Anvil HTTP rehearsal and Chromium Pixel 7 emulation passed. The Anvil rehearsal confirmed 200 purchases in 11.6 seconds after the test burst. Actual Sepolia fees and latency depend on the live RPC and sequencer. Use the read-only preflight to verify balances and quote costs before broadcasting.

## Frontend assets

The dashboard uses the presentation's Inter Tight font and design colors. The two Sarah WebP images are crops from a diptych created with the built-in image-generation tool. The prompt asked for an editorial illustration with a straight central division, Sarah celebrating education funding with a laptop on the left, and the same Sarah in a graduation gown holding a diploma on an EPFL-inspired Lausanne campus on the right. It requested warm ivory, charcoal and restrained Swiss red, with no text or logos.

## Hosted Arbitrum Sepolia rehearsal

The public audience and presenter pages use the dedicated audience controller
`0x5536502E4dA6Fd5d51B2ecef540960d770909aDd`. The deployment transaction is
`0xff9f76db29c2256ab858bbcad1b1ef560e047fb0ad5450dea8a95bc89e6b75b1`.
The relayer and state live on the rehearsal WSL host, with its systemd user
units `agentconnect-audience-api` and `agentconnect-audience-tunnel`.
The HTTPS Cloudflare Quick Tunnel is temporary. Keep the host and tunnel
running during the event. The starter's new links keep working across tunnel launches. To connect the
`sehi.li` routes to a replacement tunnel, update the frontend endpoint and
both pages' `connect-src`, then republish through GitHub Pages.

The hosted load run created 200 distinct wallets in 28 seconds. The burst of
200 purchase requests reached confirmed funding in 220.55 seconds. The audit
checked all 200 receipts and independently read each wallet's ERC-20 and
ERC-1155 balances from Arbitrum Sepolia. Sarah's loan reached exactly CHF
20,000 with zero seeded funding. Provisioning, loan opening, and purchases
used 0.001157705560716 test ETH from the relayer. Two Chromium phone contexts
and the presenter displayed completion within 27 ms of one another.
Let visitors open their wallets before the presenter cues the purchases.
For a simultaneous room-wide burst, leave time for the confirmed feed to
catch up while queued purchases remain visible on individual phones.

The private presenter token is on the rehearsal host at
`~/.local/state/agentconnect-audience/presenter.token`. Use it only in the
protected presenter view. For an event, start a fresh loan and share the
generated event link when the presenter confirms the session is open.

With the wallet-first interface and CHF-D 400 cap, a second hosted rehearsal
funded the unseeded CHF 20,000 loan with exactly 50 contributions. All 50
wallets were ready in 10.5 seconds and all 50 purchases confirmed in 56
seconds. Each verified wallet held CHF-D 1,600 and 400 participation units
after its purchase. The two-phone browser test took under two seconds from
search to the confirmation click and displayed the university dialog
on both phone views and the presenter.

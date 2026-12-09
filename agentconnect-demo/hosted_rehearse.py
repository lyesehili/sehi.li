"""Rehearse a fresh isolated Sarah loan through the hosted Arbitrum Sepolia API."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import secrets
from time import monotonic, sleep
from urllib.parse import urlsplit

import requests
from web3 import Web3


TARGET = 20_000
CHAIN = 421614


def read_secret(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ValueError("Presenter token must be a private regular file")
    return path.read_text().strip()


def rehearse(args):
    participants = args.participants
    if not 1 <= participants <= 200 or TARGET % participants:
        raise ValueError("Use a participant count up to 200 that divides the CHF 20,000 target")
    amount = TARGET // participants
    wallet_balance = args.wallet_balance or amount
    if not amount <= wallet_balance <= TARGET:
        raise ValueError("Wallet balance must cover one contribution")
    if urlsplit(args.api).scheme != "https":
        raise ValueError("Use the HTTPS address of the approved audience API")
    artifact = json.loads(args.artifact.read_text())
    manifest = json.loads(args.manifest.read_text())
    admin = read_secret(args.presenter_file)
    rpc = Web3(Web3.HTTPProvider(args.rpc, request_kwargs={"timeout": 8}))
    if rpc.eth.chain_id != CHAIN or manifest["chainId"] != CHAIN:
        raise ValueError("Expected Arbitrum Sepolia")
    relayer = rpc.to_checksum_address(manifest["relayer"])
    balance = rpc.eth.get_balance(relayer)
    if balance < rpc.to_wei(args.min_relayer_eth, "ether"):
        raise ValueError("Relayer balance is below the specified rehearsal budget")
    controller = rpc.eth.contract(address=manifest["address"], abi=artifact["AudienceDemo"]["abi"])
    if controller.functions.relayer().call() != relayer:
        raise ValueError("Relayer in manifest differs from the audience contract")
    deposit = rpc.eth.contract(address=manifest["deposit"], abi=artifact["DemoDeposit"]["abi"])
    market = rpc.eth.contract(address=manifest["loans"], abi=artifact["LoanMarketplace"]["abi"])

    def call(path, key=None, data=None, expected=200):
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        for attempt in range(8):
            try:
                response = requests.request(
                    "GET" if data is None else "POST", args.api.rstrip("/") + path,
                    headers=headers, json=data, timeout=10, allow_redirects=False,
                )
                if response.status_code == expected:
                    return response.json()
                if response.status_code not in (429, 502, 503, 504):
                    raise AssertionError(f"{path}: got HTTP {response.status_code}; expected {expected}")
            except (requests.ConnectionError, requests.Timeout):
                pass
            sleep(min(5, .3 * 2**attempt))
        raise TimeoutError(f"{path}: API unavailable after safe retries")

    def wait_for(read, description, timeout=420):
        start = monotonic()
        while monotonic() - start < timeout:
            result = read()
            if result:
                return result
            sleep(1.4)
        raise TimeoutError(f"Timed out waiting for {description}")

    def state(key=None, ledger=None):
        return call("/v1/state" if ledger is None else "/v1/state?ledger=" + ledger, key)

    assert state()["chainId"] == CHAIN and state()["online"]
    call("/v1/presenter", expected=401)
    invite = secrets.token_hex(32)
    settings = {"target": TARGET, "allocation": wallet_balance, "seeded": 0, "invite": invite}
    session_id = call("/v1/presenter/session", admin, settings, 202)["id"]

    def active():
        result = state()
        session = result["session"]
        return session and session["id"] == session_id and result

    opened = wait_for(active, "the dedicated rehearsal loan")
    loan = opened["session"]["loanId"]
    assert opened["session"]["funded"] == 0
    assert opened["session"]["maxContribution"] >= amount
    print(f"Fresh loan #{loan}, relayer starting balance {rpc.from_wei(balance, 'ether')} test ETH.", flush=True)

    identities = [secrets.token_hex(32) for _ in range(participants)]
    cohort = {"session": session_id, "invite": invite}
    call("/v1/wallet", identities[0], {**cohort, "invite": secrets.token_hex(32)}, 401)
    start = monotonic()
    # All 200 sessions are independent. Limit in-flight requests so a quick-tunnel edge can
    # retain capacity for real spectators while this batch makes progress.
    with ThreadPoolExecutor(max_workers=64) as clients:
        wallets = list(clients.map(lambda key: call("/v1/wallet", key, cohort)["address"], identities))
        assert len(set(wallets)) == participants
        assert call("/v1/wallet", identities[0], {"session": session_id})["address"] == wallets[0]

        def ready(key):
            wallet = state(key, opened["ledger"])["wallet"]
            return wallet if wallet and wallet["provisioned"] and wallet["balance"] == wallet_balance else None

        pending = set(identities)
        while pending:
            elapsed = monotonic() - start
            if elapsed >= 420:
                raise TimeoutError(f"{len(pending)} wallet mints are still pending")
            current = list(pending)
            for key, wallet in zip(current, clients.map(ready, current)):
                if wallet:
                    pending.remove(key)
            if pending:
                sleep(1.5)
        print(f"{participants} distinct on-chain wallets ready after {monotonic() - start:.1f}s.", flush=True)
        orders = [{"session": session_id, "request_id": secrets.token_hex(16), "amount": amount}
                  for _ in identities]
        call("/v1/invest", identities[0], {**orders[0], "amount": opened["session"]["maxContribution"] + 1}, 422)
        submitted = monotonic()
        statuses = list(clients.map(lambda pair: call("/v1/invest", pair[0], pair[1], 202), zip(identities, orders)))
        assert all(order["status"] in ("queued", "pending", "confirmed") for order in statuses)
        call("/v1/invest", identities[0], orders[0], 202)
        call("/v1/invest", identities[0], {**orders[0], "amount": amount - 1}, 409)
        done = wait_for(lambda: (result := active()) and result["session"]["funded"] == TARGET and result,
                        "all confirmed purchases")
        assert done["session"]["investors"] == participants and done["session"]["celebrateAt"]
        events = done["events"]
        by_wallet = {event["wallet"]: event for event in events}
        assert len(events) == len(by_wallet) == len({event["hash"] for event in events}) == participants
        assert set(by_wallet) == set(wallets)
        assert all(event["amount"] == amount and not event["seeded"] for event in events)

    def verify(address):
        event = by_wallet[address]
        receipt = rpc.eth.get_transaction_receipt(event["hash"])
        assert receipt.status == 1 and receipt.to == controller.address
        assert receipt.blockNumber == event["block"]
        assert deposit.functions.balanceOf(address).call() == (wallet_balance - amount) * 10**18
        assert market.functions.balanceOf(address, loan).call() == amount * 10**18
        return receipt.gasUsed

    duration = monotonic() - submitted
    with ThreadPoolExecutor(max_workers=5) as readers:
        purchase_gas = sum(readers.map(verify, wallets))
    assert market.functions.getLoan(loan).call()[4] == TARGET * 10**18
    assert deposit.functions.balanceOf(market.address).call() >= TARGET * 10**18
    remaining = rpc.eth.get_balance(relayer)
    report = {"chainId": CHAIN, "session": session_id, "loanId": loan, "investors": participants,
              "funded": TARGET, "purchaseConfirmationSeconds": round(duration, 2), "purchaseGas": purchase_gas,
              "relayerSpentTestEth": str(rpc.from_wei(balance - remaining, "ether")),
              "relayerRemainingTestEth": str(rpc.from_wei(remaining, "ether")),
              "firstTransaction": events[0]["hash"], "lastTransaction": events[-1]["hash"]}
    print(json.dumps(report, indent=2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", required=True)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--artifact", required=True, type=Path)
    parser.add_argument("--presenter-file", required=True, type=Path)
    parser.add_argument("--rpc", default=os.environ.get("AUDIENCE_RPC", "https://sepolia-rollup.arbitrum.io/rpc"))
    parser.add_argument("--min-relayer-eth", default="0.01")
    parser.add_argument("--participants", type=int, default=200)
    parser.add_argument("--wallet-balance", type=int, help="Starting balance in CHF-D, defaults to one contribution")
    rehearse(parser.parse_args())

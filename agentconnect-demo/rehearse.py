"""Local Anvil rehearsal of the production signing path, with 200 concurrent audience clients."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

import requests
import uvicorn
from web3 import Web3
from web3.exceptions import ContractLogicError

from deploy import deploy
from service import Chain, Runtime, create_app

LOCAL_KEY = "0x" + "1".zfill(64)  # Disposable local Anvil key, funded only in this rehearsal.


def wait_for(probe, label, timeout=25):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = probe()
        if result:
            return result
        sleep(.08)
    raise AssertionError(f"Timed out waiting for {label}")


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def run(args, work):
    host = "127.0.0.1"
    rpc_port = free_port()
    api_port = args.port or free_port()
    rpc = f"http://{host}:{rpc_port}"
    url = f"http://{host}:{api_port}"
    anvil = subprocess.Popen([
        args.anvil, "--host", host, "--port", str(rpc_port), "--accounts", "0",
        "--gas-price", "1000000000", "--base-fee", "1000000000", "--silent",
    ])
    server = None
    thread = None
    try:
        w3 = Web3(Web3.HTTPProvider(rpc, request_kwargs={"timeout": 2}))
        wait_for(w3.is_connected, "Anvil")
        signer = w3.eth.account.from_key(LOCAL_KEY)
        w3.provider.make_request("anvil_setBalance", [signer.address, hex(w3.to_wei(10, "ether"))])
        manifest_path = work / "deployment.json"
        manifest = deploy(SimpleNamespace(rpc=rpc, artifact=args.artifact, manifest=manifest_path,
                                          local=True, relayer=signer.address, max_eth="1"), LOCAL_KEY)
        os.environ["AUDIENCE_CONFIRMATIONS"] = "1"
        os.environ["AUDIENCE_MAX_GWEI"] = "100"
        chain = Chain(rpc, manifest, json.loads(args.artifact.read_text()), LOCAL_KEY, allow_local=True)
        admin, invite = secrets.token_hex(32), secrets.token_hex(32)
        runtime = Runtime(chain, work / "demo.sqlite", admin)
        app = create_app(runtime, ["http://localhost:8000", "http://127.0.0.1:8000"])
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=api_port, log_level="warning", access_log=False))
        thread = Thread(target=server.run, daemon=True)
        thread.start()
        wait_for(lambda: server.started and runtime.fresh(), "HTTP API")

        def request(path, key=None, data=None, expected=200):
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            if data is None:
                response = requests.get(url + path, headers=headers, timeout=12)
            else:
                response = requests.post(url + path, headers=headers, json=data, timeout=12)
            assert response.status_code == expected, (path, expected, response.status_code, response.text)
            return response.json()

        def state(key=None):
            return request("/v1/state", key)

        settings = {"target": 20_000, "allocation": 100, "seeded": 1, "invite": invite}
        request("/v1/presenter", expected=401)
        request("/v1/presenter/session", secrets.token_hex(32), settings, 401)
        request("/v1/presenter/session", admin, {**settings, "target": 21_000}, 422)
        first = request("/v1/presenter/session", admin, settings, 202)["id"]
        wait_for(lambda: state()["session"] and state()["session"]["id"] == first, "seeded loan")
        view = state()
        assert view["session"]["funded"] == 1 and view["session"]["investors"] == 0 and view["events"][0]["seeded"]
        if args.serve:
            print(f"Audience http://localhost:8000/projects/AgentConnect/demo/#join={invite}", flush=True)
            print(f"Presenter token (local rehearsal only): {admin}", flush=True)
            while thread.is_alive():
                sleep(.5)
            return

        clients = [secrets.token_hex(32) for _ in range(201)]
        join = {"session": first, "invite": invite}
        request("/v1/wallet", clients[0], {**join, "invite": "0" * 64}, 401)
        request("/v1/wallet", clients[0], {**join, "target": 1}, 422)
        with ThreadPoolExecutor(max_workers=201) as pool:
            wallets = list(pool.map(lambda key: request("/v1/wallet", key, join)["address"], clients))
        assert len(set(wallets)) == 201
        assert request("/v1/wallet", clients[0], {"session": first})["address"] == wallets[0]
        wait_for(lambda: state(clients[200])["wallet"]["provisioned"], "201 minted audience wallets", 90)
        assert state(clients[0])["wallet"]["balance"] == 100
        assert state(secrets.token_hex(32))["wallet"] is None
        assert chain.demo.functions.walletAddress(first, "0x" + hashlib.sha256(
            clients[0].encode()).hexdigest()).call() == wallets[0]
        data = {"session": first, "request_id": secrets.token_hex(16), "amount": 100}
        request("/v1/invest", clients[0], {**data, "amount": 101}, 422)
        try:
            chain.demo.functions.invest(first, "0x" + "01" * 32, 100).call({"from": wallets[0]})
        except ContractLogicError:
            pass
        else:
            raise AssertionError("Public contract call was unexpectedly authorized")
        print("201 concurrent joins, isolated wallet identities, persistence, invalid access and balance limits passed.",
              flush=True)

        lost_reply = Event()
        real_send = chain.eth.send_raw_transaction

        def lose_one_reply(raw):
            result = real_send(raw)
            if not lost_reply.is_set():
                lost_reply.set()
                raise requests.ConnectionError("Injected lost RPC response after acceptance")
            return result

        chain.eth.send_raw_transaction = lose_one_reply
        w3.provider.make_request("evm_setAutomine", [False])
        request("/v1/invest", clients[0], data, 202)
        wait_for(lost_reply.is_set, "accepted transaction with lost RPC response")
        pending = wait_for(lambda: (wallet := state(clients[0])["wallet"])["purchase"]["status"] == "pending"
                           and wallet, "pending state")
        assert pending["tokens"] == 0 and state()["session"]["funded"] == 1
        request("/v1/invest", clients[0], data, 202)
        request("/v1/invest", clients[0], {**data, "amount": 99}, 409)
        request("/v1/presenter/session", admin, {**settings, "invite": secrets.token_hex(32)}, 409)
        for _ in range(2):
            w3.provider.make_request("evm_mine", [])
        w3.provider.make_request("evm_setAutomine", [True])
        wait_for(lambda: state(clients[0])["wallet"]["tokens"] == 100, "reconciled transaction")
        print("Delayed confirmation, lost RPC response, duplicate submission and rotation lock passed.", flush=True)

        start = monotonic()
        with ThreadPoolExecutor(max_workers=200) as pool:
            outcomes = list(pool.map(lambda key: request("/v1/invest", key, data, 202), clients[1:199]))
        assert all(result["status"] in ("queued", "pending", "confirmed") for result in outcomes)
        last = {"session": first, "request_id": secrets.token_hex(16), "amount": 99}
        request("/v1/invest", clients[200], {**last, "amount": 100}, 409)
        wait_for(lambda: state()["session"]["funded"] == 19_901, "199 full contributions", 100)
        request("/v1/invest", clients[200], last, 202)
        completed = wait_for(lambda: (view := state())["session"]["funded"] == 20_000 and view, "exactly 100%", 25)
        total_users = completed["session"]["investors"]
        assert total_users == 200
        print(f"Confirmed {total_users} contributions in {monotonic() - start:.1f} seconds", flush=True)
        hashes = {event["hash"] for event in completed["events"]}
        assert len(hashes) == total_users + 1
        assert state(clients[0])["session"] == state(clients[200])["session"]
        assert state(clients[0])["wallet"]["balance"] == 0
        assert state(clients[200])["wallet"]["balance"] == 1
        deposit = w3.eth.contract(address=manifest["deposit"], abi=chain_artifact(args, "DemoDeposit"))
        loans = w3.eth.contract(address=manifest["loans"], abi=chain_artifact(args, "LoanMarketplace"))
        loan = completed["session"]["loanId"]
        assert loans.functions.balanceOf(wallets[0], loan).call() == 100 * 10**18
        assert loans.functions.balanceOf(wallets[200], loan).call() == 99 * 10**18
        assert deposit.functions.balanceOf(wallets[200]).call() == 10**18
        assert deposit.functions.balanceOf(manifest["loans"]).call() == 20_000 * 10**18
        with ThreadPoolExecutor(max_workers=12) as pool:
            receipts = list(pool.map(w3.eth.get_transaction_receipt, hashes))
        provision_hashes = [row[0] for row in runtime.db.execute(
            "SELECT tx FROM jobs WHERE kind='provision' AND status='confirmed'"
        ).fetchall()]
        provision_gas = sum(w3.eth.get_transaction_receipt(tx).gasUsed for tx in provision_hashes)
        print("Gas units: deployment", manifest["gasUsed"], "wallet provisioning (batches",
              len(provision_hashes), ")", provision_gas, "seed and all purchases", sum(receipt.gasUsed for receipt in receipts),
              flush=True)
        fresh = request("/v1/presenter/session", admin, {**settings, "invite": secrets.token_hex(32), "seeded": 0},
                        202)["id"]
        wait_for(lambda: state()["session"]["id"] == fresh, "fresh loan")
        assert state()["session"]["funded"] == 0 and not state()["events"]
        assert loans.functions.balanceOf(wallets[0], loan).call() == 100 * 10**18
        request("/v1/invest", clients[200], last, 409)
        request("/v1/wallet", clients[0], {"session": fresh, "invite": invite}, 401)
        print("Exact cap, synchronized state, real ERC-20/ERC-1155 balances and fresh immutable loan passed.",
              flush=True)
    finally:
        if server:
            server.should_exit = True
        if thread:
            thread.join(8)
        anvil.terminate()
        anvil.wait(timeout=6)


def chain_artifact(args, name):
    return json.loads(args.artifact.read_text())[name]["abi"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anvil", default="anvil")
    parser.add_argument("--artifact", required=True, type=Path)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--port", type=int)
    with TemporaryDirectory(prefix="agentconnect-audience-") as directory:
        run(parser.parse_args(), Path(directory))

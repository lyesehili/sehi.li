"""Read-only preflight and explicitly gated Arbitrum Sepolia deployment."""
import argparse
from getpass import getpass
import json
import os
from pathlib import Path

from web3 import Web3

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--rpc", default=os.environ.get("AUDIENCE_RPC"))
parser.add_argument("--artifact", required=True, type=Path)
parser.add_argument("--manifest", type=Path)
parser.add_argument("--relayer", required=True)
parser.add_argument("--deployer", help="Public deployer address for read-only preflight")
parser.add_argument("--key-file", type=Path, help="Private deployment key file with mode 0600")
parser.add_argument("--max-eth", required=True)
parser.add_argument("--min-relayer-eth", default="0.02")
mode = parser.add_mutually_exclusive_group(required=True)
mode.add_argument("--local", action="store_true")
mode.add_argument("--preflight-arbitrum-sepolia", action="store_true")
mode.add_argument("--broadcast-arbitrum-sepolia", action="store_true")


def inspect_deployment(args, sender):
    w3 = Web3(Web3.HTTPProvider(args.rpc, request_kwargs={"timeout": 8, "allow_redirects": False}))
    chain_id = 31337 if args.local else 421614
    if w3.eth.chain_id != chain_id:
        raise SystemExit("RPC chain does not match the selected network")
    sender = Web3.to_checksum_address(sender)
    relayer = Web3.to_checksum_address(args.relayer)
    if not args.local and sender == relayer:
        raise SystemExit("Use separate public deployer and audience relayer accounts")
    build = json.loads(args.artifact.read_text())["AudienceDemo"]
    factory = w3.eth.contract(abi=build["abi"], bytecode=build["bytecode"])
    constructor = factory.constructor(relayer)
    estimated = constructor.estimate_gas({"from": sender})
    gas = (estimated * 125 + 99) // 100
    price = w3.eth.gas_price * 12 // 10
    sender_eth = w3.eth.get_balance(sender)
    relay_eth = w3.eth.get_balance(relayer)
    print(json.dumps({
        "chainId": chain_id, "deployer": sender, "relayer": relayer,
        "deployerEth": str(w3.from_wei(sender_eth, "ether")),
        "relayerEth": str(w3.from_wei(relay_eth, "ether")),
        "estimatedGas": estimated,
        "maximumDeploymentEth": str(w3.from_wei(gas * price, "ether")),
    }), flush=True)
    if gas * price > min(w3.to_wei(args.max_eth, "ether"), sender_eth):
        raise SystemExit("Deployment requires more than the fee ceiling or deployer balance")
    if not args.local and relay_eth < w3.to_wei(getattr(args, "min_relayer_eth", "0.02"), "ether"):
        raise SystemExit("Dedicated relayer balance is below the rehearsal budget")
    return w3, build, constructor, chain_id, gas, price, relayer


def deploy(args, key):
    if not args.manifest or args.manifest.exists():
        raise SystemExit("Provide a new manifest path before broadcasting")
    signer = Web3().eth.account.from_key(key)
    w3, build, constructor, chain_id, gas, price, relayer = inspect_deployment(args, signer.address)
    transaction = constructor.build_transaction({
        "from": signer.address, "chainId": chain_id, "gas": gas,
        "gasPrice": price, "nonce": w3.eth.get_transaction_count(signer.address, "pending"),
    })
    signed = signer.sign_transaction(transaction)
    print("Deployment transaction:", Web3.to_hex(signed.hash), flush=True)
    w3.eth.send_raw_transaction(signed.raw_transaction)
    receipt = w3.eth.wait_for_transaction_receipt(signed.hash, timeout=120)
    if receipt.status != 1:
        raise SystemExit("Deployment reverted")
    contract = w3.eth.contract(address=receipt.contractAddress, abi=build["abi"])
    manifest = {"chainId": chain_id, "address": contract.address, "block": receipt.blockNumber,
                "transactionHash": Web3.to_hex(signed.hash), "gasUsed": receipt.gasUsed, "relayer": relayer}
    for name in ("deposit", "loans", "walletImplementation"):
        manifest[name] = getattr(contract.functions, name)().call()
    with args.manifest.open("x") as file:
        json.dump(manifest, file, indent=2)
        file.write("\n")
    return manifest


if __name__ == "__main__":
    args = parser.parse_args()
    if not args.rpc:
        parser.error("set AUDIENCE_RPC or pass --rpc")
    if args.preflight_arbitrum_sepolia:
        if not args.deployer:
            parser.error("read-only preflight requires --deployer")
        inspect_deployment(args, args.deployer)
    else:
        if args.key_file:
            key_file = args.key_file
            if not key_file.is_file() or key_file.is_symlink() or key_file.stat().st_mode & 0o077:
                parser.error("--key-file must point to a private regular file")
            deploy(args, key_file.read_text().strip())
        else:
            deploy(args, getpass("Deployment private key: "))

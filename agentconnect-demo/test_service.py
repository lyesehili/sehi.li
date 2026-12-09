"""ASGI and durable queue tests. Chain responses are controlled here; contract tests use Foundry."""
import asyncio
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest

import httpx
from web3 import Web3

from service import Chain, Runtime, Snapshot, create_app


class ChainFixture:
    chain_id = 31337
    address = "0x" + "00" * 20
    signer = SimpleNamespace(address="0x" + "11" * 20)

    def __init__(self):
        self.next = self.snapshot = Snapshot(0, b"", int(time.time()), None, [])
        self.eth = self
        self.sent = {}
        self.mined = {}
        self.fail_next_send = False
        self.sign_count = 0

    def read(self, known_openings=None):
        return self.next

    def wallet(self, session, wallet_id):
        return Web3.to_checksum_address(Web3.keccak(hexstr=session + wallet_id)[-20:])

    def sign(self, job, nonce, previous=None):
        self.sign_count += 1
        return {"hash": f"0x{nonce + 100:064x}", "raw": hex(nonce), "price": 10, "gas": 300_000}

    def send_raw_transaction(self, raw):
        nonce = int(raw, 16)
        hash_value = (nonce + 100).to_bytes(32, "big")
        if nonce not in self.sent:
            self.sent[nonce] = hash_value
        if self.fail_next_send:
            self.fail_next_send = False
            raise TimeoutError()
        return hash_value

    def receipt(self, variants):
        return next((self.mined[variant["hash"]] for variant in variants if variant["hash"] in self.mined), None)

    def get_transaction_count(self, _, block_identifier):
        # An acknowledgement and a receipt are independent, especially during RPC timeouts.
        return len(self.sent) if block_identifier == "pending" else len(self.mined)

    def get_transaction(self, hash_value):
        return hash_value

    def get_block(self, number):
        return SimpleNamespace(hash=bytes([number]))


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.work = TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.admin = secrets.token_hex(32)
        self.invite = secrets.token_hex(32)
        self.chain = ChainFixture()
        self.database = Path(self.work.name) / "state.db"
        self.runtime = Runtime(self.chain, self.database, self.admin)
        self.runtime.reconcile()
        app = create_app(self.runtime, ["https://sehi.li"])
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.settings = {"target": 20_000, "allocation": 100, "seeded": 0, "invite": self.invite}
        status = await self.call("/v1/presenter/session", self.admin, self.settings, 202)
        self.session = status["id"]
        self.chain.next = Snapshot(1, b"\x01", int(time.time()), {
            "id": self.session, "loanId": 1, "target": 20_000, "allocation": 100,
            "seeded": 0, "funded": 0, "investors": 0, "deadline": int(time.time()) + 3000,
        }, [])
        # Fixture stands in for the already-mined setup transaction.
        self.runtime.db.execute("UPDATE jobs SET status='confirmed' WHERE kind='open'")
        self.runtime.reconcile()

    async def call(self, path, key=None, body=None, expected=200):
        headers = {"Authorization": "Bearer " + key} if key else {}
        if body is None:
            response = await self.client.get(path, headers=headers)
        else:
            response = await self.client.post(path, headers=headers, json=body)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    async def join(self, key):
        return await self.call("/v1/wallet", key, {"session": self.session, "invite": self.invite})

    def order(self, amount=100):
        return {"session": self.session, "request_id": secrets.token_hex(16), "amount": amount}

    async def test_two_hundred_concurrent_clients_and_exact_reservation_cap(self):
        keys = [secrets.token_hex(32) for _ in range(201)]
        wallets = await asyncio.gather(*(self.join(key) for key in keys))
        self.assertEqual(len({wallet["address"] for wallet in wallets}), 201)
        self.assertEqual(await self.join(keys[0]), wallets[0])
        self.assertIsNone((await self.call("/v1/state", keys[0]))["wallet"]["balance"])
        await self.call("/v1/invest", keys[0], self.order(), 409)
        self.runtime.stage_wallets()
        batches = self.runtime.db.execute("SELECT wallet FROM jobs WHERE kind='provision'").fetchall()
        self.assertEqual(len(batches), 21)
        self.chain.next.balances.update({wallet["address"]: (100, 0) for wallet in wallets})
        self.runtime.db.execute("UPDATE jobs SET status='confirmed' WHERE kind='provision'")
        self.assertEqual((await self.call("/v1/state", keys[0]))["wallet"]["balance"], 100)
        await self.call("/v1/invest", keys[0], self.order(101), 422)
        orders = [self.order() for _ in keys]
        await asyncio.gather(*(self.call("/v1/invest", key, order, 202) for key, order in zip(keys[:200], orders)))
        await self.call("/v1/invest", keys[200], orders[200], 409)
        await self.call("/v1/invest", keys[0], orders[0], 202)
        await self.call("/v1/invest", keys[0], {**orders[0], "amount": 99}, 409)
        await self.call("/v1/invest", keys[0], self.order(), 202)
        view = await self.call("/v1/state")
        self.assertEqual(view["session"]["available"], 0)
        self.assertEqual(view["session"]["funded"], 0)
        self.assertEqual(self.runtime.db.execute("SELECT COUNT(*) FROM jobs WHERE kind='invest'").fetchone()[0], 200)

    async def test_rpc_loss_restart_failed_receipt_and_retry(self):
        key = secrets.token_hex(32)
        wallet = await self.join(key)
        self.chain.next.balances[wallet["address"]] = (100, 0)
        first = self.order()
        await self.call("/v1/invest", key, first, 202)
        self.chain.fail_next_send = True
        self.runtime.broadcast()
        view = await self.call("/v1/state", key)
        purchase = view["wallet"]["purchase"]
        self.assertEqual(purchase["status"], "pending")
        self.assertEqual(view["session"]["funded"], 0)
        self.assertEqual(self.chain.sign_count, 1)
        self.runtime.db.close()
        self.runtime = Runtime(self.chain, self.database, self.admin)
        self.runtime.broadcast()
        self.assertEqual(self.chain.sign_count, 1, "Restart must not sign a second transaction")
        self.chain.mined[purchase["hash"]] = SimpleNamespace(
            blockNumber=1, blockHash=b"\x01", status=0, transactionHash=bytes.fromhex(purchase["hash"][2:]),
        )
        self.runtime.reconcile()
        self.assertEqual(self.runtime.state(None, "")["session"]["available"], 20_000)
        row = self.runtime.db.execute("SELECT * FROM jobs WHERE kind='invest'").fetchone()
        self.assertEqual(row["status"], "failed")
        from service import Purchase, digest
        self.runtime.invest(Purchase(**self.order()), digest(key))
        self.runtime.broadcast()
        self.assertEqual(set(self.chain.sent), {0, 1})
        hash_bytes = self.chain.sent[1]
        self.chain.mined[Web3.to_hex(hash_bytes)] = SimpleNamespace(
            blockNumber=2, blockHash=b"\x02", status=1, transactionHash=hash_bytes,
        )
        self.chain.next = Snapshot(2, b"\x02", int(time.time()),
                                   {**self.chain.next.session, "funded": 100, "investors": 1},
                                   [{"wallet": wallet["address"], "amount": 100, "hash": Web3.to_hex(hash_bytes)}],
                                   balances={wallet["address"]: (0, 100)})
        self.runtime.reconcile()
        self.assertEqual(self.runtime.state(digest(key), "")["wallet"]["tokens"], 100)
        self.assertEqual(self.runtime.state(None, "")["session"]["funded"], 100)

    async def test_public_entry_creates_a_wallet_without_an_invitation(self):
        key = secrets.token_hex(32)
        body = {"session": self.session}
        await self.call("/v1/wallet", key, body, 401)
        self.runtime.public_entry = True
        address = await self.call("/v1/wallet", key, body)
        self.assertEqual(address, await self.call("/v1/wallet", key, body))
        self.assertTrue((await self.call("/v1/state", key))["publicEntry"])
        self.assertEqual(address["address"], (await self.call("/v1/state", key))["wallet"]["address"])

    async def test_contribution_limit_is_distinct_from_wallet_balance(self):
        self.runtime.max_contribution = 400
        key = secrets.token_hex(32)
        wallet = await self.join(key)
        self.chain.next.balances[wallet["address"]] = (2_000, 0)
        self.chain.next.session["allocation"] = 2_000
        self.assertEqual((await self.call("/v1/state", key))["session"]["maxContribution"], 400)
        await self.call("/v1/invest", key, self.order(401), 422)
        await self.call("/v1/invest", key, self.order(400), 202)

    async def test_access_limits_and_cross_origin(self):
        key = secrets.token_hex(32)
        await self.call("/v1/presenter", key, expected=401)
        await self.call("/v1/presenter/session", key, self.settings, 401)
        await self.call("/v1/wallet", key, {"session": self.session, "invite": key}, 401)
        await self.call("/v1/invest", key, self.order(), 401)
        await self.call("/v1/presenter/session", self.admin, {**self.settings, "seeded": 20_000}, 422)
        response = await self.client.post("/v1/wallet", content=b"x" * 2050)
        self.assertEqual(response.status_code, 413)
        for origin, expected in (("https://sehi.li", 200), ("https://unrelated.invalid", 400)):
            response = await self.client.options("/v1/invest", headers={
                "origin": origin, "access-control-request-method": "POST", "access-control-request-headers":
                "authorization,content-type",
            })
            self.assertEqual(response.status_code, expected)


class ChainReadTests(unittest.TestCase):
    def test_arbitrum_event_scan_uses_l2_blocks(self):
        chain = Chain.__new__(Chain)
        chain.chain_id = 421614
        chain.confirmations = 2
        chain.deployed_at = 336_099_431
        chain.address = "0x" + "11" * 20
        chain.snapshot = None
        session = b"\x01" * 32
        block = SimpleNamespace(hash=b"\x02" * 32, timestamp=1_796_000_000)
        requests = []
        chain.eth = SimpleNamespace(
            block_number=336_099_700, get_block=lambda _: block,
            get_logs=lambda params: requests.append(params) or [],
        )
        contract_session = SimpleNamespace(
            call=lambda **_: (session, 1, 12_297_201, 1_796_020_000, 20_000, 100, 0, 0, 0),
        )
        chain.demo = SimpleNamespace(functions=SimpleNamespace(active=lambda: contract_session))
        self.assertEqual(chain.read().session["id"], Web3.to_hex(session))
        self.assertEqual(requests[0]["fromBlock"], 336_099_431)
        self.assertEqual(requests[0]["toBlock"], 336_099_699)
        chain.read({Web3.to_hex(session): 336_099_572})
        self.assertEqual(requests[-1]["fromBlock"], 336_099_572)


if __name__ == "__main__":
    unittest.main()

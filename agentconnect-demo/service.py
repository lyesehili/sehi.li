"""Isolated FastAPI audience runtime. Run one process per database and relayer."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
import fcntl
import hashlib
import hmac
import json
import logging
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field
from requests import Session as HttpSession
from web3 import Web3
from web3.exceptions import ContractLogicError, TransactionNotFound

LOG = logging.getLogger("audience")
MAX_WALLETS = 400
MAX_ATTEMPTS = 2
PIPELINE = 12
UNIT = 10**18
PROVISION_BATCH = 10
SECRET = re.compile(r"[a-f0-9]{64}")
CONTRACT_NAMES = ("deposit", "loans", "walletImplementation")


def digest(secret):
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


def verify(secret, expected):
    return bool(secret and SECRET.fullmatch(secret) and hmac.compare_digest(digest(secret), expected))


def unauthorized():
    return HTTPException(401, "Use the event link to open your demo wallet.")


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Join(StrictModel):
    session: str = Field(pattern=r"^0x[a-f0-9]{64}$")
    invite: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class Purchase(StrictModel):
    session: str = Field(pattern=r"^0x[a-f0-9]{64}$")
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    amount: int = Field(ge=1, le=100_000)


class OpenSession(StrictModel):
    target: int = Field(ge=1, le=100_000)
    allocation: int = Field(ge=1, le=100_000)
    seeded: int = Field(ge=0, le=99_999)
    invite: str = Field(pattern=r"^[a-f0-9]{64}$")


@dataclass
class Snapshot:
    block: int
    hash: bytes
    timestamp: int
    session: dict | None
    events: list
    rewound: bool = False
    ledger: str = ""
    balances: dict = field(default_factory=dict)


class Chain:
    def __init__(self, rpc, deployment, artifact, key, allow_local=False):
        session = HttpSession()
        session.trust_env = False
        self.w3 = Web3(Web3.HTTPProvider(
            rpc, request_kwargs={"timeout": 4, "allow_redirects": False}, session=session,
            exception_retry_configuration=None,
        ))
        self.eth = self.w3.eth
        self.chain_id = self.eth.chain_id
        if self.chain_id != deployment["chainId"] or (
            self.chain_id != 421614 and not (allow_local and self.chain_id == 31337)
        ):
            raise ValueError("Wrong chain for the audience deployment")
        self.address = Web3.to_checksum_address(deployment["address"])
        self.deployed_at = deployment["block"]
        self.demo = self.eth.contract(address=self.address, abi=artifact["AudienceDemo"]["abi"])
        self.provision_event = self.demo.events.WalletProvisioned()
        self.investment_event = self.demo.events.Investment()
        self.signer = self.eth.account.from_key(key)
        if self.demo.functions.relayer().call() != self.signer.address:
            raise ValueError("Configured signer is not this deployment's relayer")
        addresses = {
            name: getattr(self.demo.functions, name)().call()
            for name in CONTRACT_NAMES
        }
        if any(addresses[name] != deployment[name] for name in CONTRACT_NAMES):
            raise ValueError("Audience deployment addresses differ from manifest")
        self.implementation = bytes.fromhex(addresses["walletImplementation"][2:])
        self.confirmations = max(1, int(os.getenv("AUDIENCE_CONFIRMATIONS", "2")))
        self.gas_cap = int(os.getenv("AUDIENCE_GAS_CAP", "3000000"))
        self.price_cap = self.w3.to_wei(os.getenv("AUDIENCE_MAX_GWEI", "0.25" if self.chain_id == 421614 else "3"), "gwei")
        self.snapshot = None

    def wallet(self, session_id, wallet_id):
        salt = self.w3.keccak(bytes.fromhex(session_id[2:] + wallet_id))
        proxy = bytes.fromhex("3d602d80600a3d3981f3363d3d373d3d3d363d73") + self.implementation
        proxy += bytes.fromhex("5af43d82803e903d91602b57fd5bf3")
        address = self.w3.keccak(b"\xff" + bytes.fromhex(self.address[2:]) + salt + self.w3.keccak(proxy))[-20:]
        return Web3.to_checksum_address(address)

    def read(self, known_openings=None):
        safe = max(0, self.eth.block_number - self.confirmations + 1)
        block = self.eth.get_block(safe)
        old = self.snapshot
        if old and old.hash == block.hash:
            return old
        rewound = bool(old and (safe < old.block or self.eth.get_block(old.block).hash != old.hash))
        raw = self.demo.functions.active().call(block_identifier=safe) if safe >= self.deployed_at else None
        if not raw or not any(raw[0]):
            return Snapshot(safe, block.hash, block.timestamp, None, [], rewound)
        session_id, loan, opened, deadline, target, allocation, seeded, funded, investors = raw
        session_id = Web3.to_hex(session_id)
        same = old and old.session and old.session["id"] == session_id and not rewound
        events = list(old.events) if same else []
        balances = dict(old.balances) if same else {}
        if old and not rewound:
            start = old.block + 1
        elif self.chain_id == 421614:
            # Arbitrum's Solidity block.number is based on L1. Log queries use L2 block numbers.
            start = (known_openings or {}).get(session_id, self.deployed_at)
        else:
            start = opened
        for origin in range(start, safe + 1, 2000):
            # A single address-only scan avoids slow topic-filter queries on public Sepolia RPCs.
            # Decode the contract's events and validate the indexed session locally.
            logs = self.eth.get_logs({
                "address": self.address, "fromBlock": origin, "toBlock": min(origin + 1999, safe),
            })
            for raw_log in sorted(logs, key=lambda entry: (entry.blockNumber, entry.logIndex)):
                topics = raw_log.topics
                if len(topics) < 2 or Web3.to_hex(topics[1]) != session_id:
                    continue
                signature = Web3.to_hex(topics[0])
                if signature == self.provision_event.topic:
                    log = self.provision_event.process_log(raw_log)
                    balances[log.args.wallet] = (log.args.cash // UNIT, 0)
                    continue
                if signature != self.investment_event.topic:
                    continue
                log = self.investment_event.process_log(raw_log)
                balances[log.args.wallet] = (log.args.cash // UNIT, log.args.tokens // UNIT)
                events.append({
                    "hash": Web3.to_hex(log.transactionHash),
                    "index": log.logIndex,
                    "block": log.blockNumber,
                    "amount": log.args.amount,
                    "wallet": log.args.wallet,
                    "seeded": log.args.seeded,
                })
        if sum(event["amount"] for event in events) != funded or sum(not event["seeded"] for event in events) != investors:
            raise RuntimeError("Confirmed event totals do not match the contract")
        celebration = None
        if funded == target:
            celebration = old.session.get("celebrateAt") if same else None
            if celebration is None:
                final_block = self.eth.get_block(events[-1]["block"])
                celebration = max(final_block.timestamp + 4, time.time() + 2) if same else final_block.timestamp + 4
        return Snapshot(safe, block.hash, block.timestamp, {
            "id": session_id, "celebrateAt": celebration, "loanId": loan, "target": target, "allocation": allocation,
            "seeded": seeded, "funded": funded, "investors": investors, "deadline": deadline,
        }, events, rewound, hashlib.sha256(json.dumps(events).encode()).hexdigest(), balances)

    def sign(self, job, nonce, previous=None):
        if job["kind"] == "open":
            args = json.loads(job["wallet"])
            operation = self.demo.functions.open(job["session"], *args)
        elif job["kind"] == "provision":
            operation = self.demo.functions.provision(job["session"], json.loads(job["wallet"]))
        else:
            operation = self.demo.functions.invest(job["session"], "0x" + job["wallet"], job["amount"])
        # The legacy gas-price recommendation can include our own latest transactions.
        # Use the current base fee instead so sequential sponsored purchases do not ratchet it upward.
        base_fee = self.eth.get_block("latest").get("baseFeePerGas")
        if base_fee is None:
            raise RuntimeError("RPC did not return the chain base fee")
        price = max(base_fee * 12 // 10, previous["price"] * 12 // 10 + 1 if previous else 1)
        if price > self.price_cap:
            raise RuntimeError("Fee ceiling reached")
        if previous:
            gas = previous["gas"]
        else:
            estimated = operation.estimate_gas({"from": self.signer.address})
            gas = (estimated * 125 + 99) // 100
        if gas > self.gas_cap or price * gas > self.eth.get_balance(self.signer.address):
            raise RuntimeError("Gas limit or signer balance exceeded")
        tx = operation.build_transaction({
            "from": self.signer.address, "nonce": nonce, "gas": gas,
            "gasPrice": price, "chainId": self.chain_id, "value": 0,
        })
        signed = self.signer.sign_transaction(tx)
        return {"hash": Web3.to_hex(signed.hash), "raw": Web3.to_hex(signed.raw_transaction), "price": price, "gas": gas}

    def receipt(self, variants):
        for variant in reversed(variants):
            try:
                return self.eth.get_transaction_receipt(variant["hash"])
            except TransactionNotFound:
                continue
        return None


class Runtime:
    def __init__(self, chain, database, admin_secret, max_contribution=None, public_entry=False):
        if not SECRET.fullmatch(admin_secret):
            raise ValueError("AUDIENCE_ADMIN_TOKEN must be 32 random bytes in lowercase hex")
        if max_contribution is not None and not 1 <= max_contribution <= 100_000:
            raise ValueError("AUDIENCE_MAX_CONTRIBUTION must be between 1 and 100000")
        self.admin = digest(admin_secret)
        self.chain = chain
        self.max_contribution = max_contribution
        self.public_entry = public_entry
        self.lock = threading.RLock()
        self.db = sqlite3.connect(database, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS deployment (identity TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS checkpoint (
                id INTEGER PRIMARY KEY CHECK (id=1), block INTEGER NOT NULL, hash BLOB NOT NULL
            );
            CREATE TABLE IF NOT EXISTS invitations (session TEXT PRIMARY KEY, secret TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS wallets (
                session TEXT NOT NULL, identity TEXT NOT NULL, address TEXT NOT NULL,
                provision_job INTEGER, attempts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(session, identity)
            );
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, session TEXT NOT NULL, wallet TEXT NOT NULL,
                request_id TEXT NOT NULL, amount INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'queued',
                nonce INTEGER, variants TEXT NOT NULL DEFAULT '[]', tx TEXT, sent REAL NOT NULL DEFAULT 0,
                fee REAL NOT NULL DEFAULT 0, block INTEGER,
                UNIQUE(session, wallet, request_id)
            );
            CREATE INDEX IF NOT EXISTS jobs_work ON jobs(status, id);
            CREATE INDEX IF NOT EXISTS jobs_session ON jobs(session, kind, status);
        """)
        identity = f"{chain.chain_id}:{chain.address}:{chain.signer.address}"
        saved = self.db.execute("SELECT identity FROM deployment").fetchone()
        if saved and saved[0] != identity:
            raise ValueError("Database belongs to another audience deployment")
        self.db.execute("INSERT OR IGNORE INTO deployment VALUES (?)", (identity,))
        self.updated = 0.0
        self.problem = False

    @contextmanager
    def write(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.db.rollback()
                raise
            else:
                self.db.commit()

    def fresh(self):
        return not self.problem and time.monotonic() - self.updated < 12

    def current(self, session_id):
        snapshot = self.chain.snapshot
        if not self.fresh():
            raise HTTPException(503, "Chain connection is recovering. Try again shortly.")
        if not snapshot or not snapshot.session or snapshot.session["id"] != session_id:
            raise HTTPException(409, "The presenter has changed the demo session.")
        return snapshot.session

    def wallet_row(self, session_id, wallet_id):
        return self.db.execute(
            "SELECT address,provision_job,attempts FROM wallets WHERE session=? AND identity=?", (session_id, wallet_id)
        ).fetchone()

    def job_dict(self, row):
        return {"status": row["status"], "hash": row["tx"], "amount": row["amount"]} if row else None

    def state(self, wallet_id, ledger):
        with self.lock:
            snapshot = self.chain.snapshot
            session = snapshot.session if snapshot else None
            result = {"chainId": self.chain.chain_id, "session": None, "online": self.fresh(), "serverTime": time.time(),
                      "wallet": None, "events": [], "ledger": "", "publicEntry": self.public_entry}
            if not session:
                return result
            sid = session["id"]
            outstanding = self.db.execute(
                "SELECT SUM(amount) FROM jobs WHERE session=? AND kind='invest' AND status IN ('queued','pending')",
                (sid,),
            ).fetchone()[0] or 0
            rotation = self.db.execute(
                "SELECT 1 FROM jobs WHERE kind='open' AND status IN ('queued','pending')"
            ).fetchone()
            result["session"] = {**session, "available": max(0, session["target"] - session["funded"] - outstanding),
                                 "maxContribution": min(session["allocation"], self.max_contribution or session["allocation"]),
                                 "closing": bool(rotation), "expired": session["deadline"] <= time.time()}
            result["ledger"] = snapshot.ledger
            if ledger != snapshot.ledger:
                result["events"] = snapshot.events
            else:
                result["events"] = None
            if wallet_id and (wallet := self.wallet_row(sid, wallet_id)):
                balance = snapshot.balances.get(wallet["address"])
                provision = self.db.execute(
                    "SELECT status FROM jobs WHERE id=?", (wallet["provision_job"],)
                ).fetchone()
                provision_failed = bool(provision and provision["status"] == "failed" and wallet["attempts"] >= 2)
                job = self.db.execute(
                    "SELECT * FROM jobs WHERE session=? AND wallet=? AND kind='invest' ORDER BY id DESC LIMIT 1",
                    (sid, wallet_id),
                ).fetchone()
                result["wallet"] = {
                    "address": wallet["address"], "balance": balance[0] if balance else None,
                    "tokens": balance[1] if balance else None, "provisioned": balance is not None,
                    "provisionFailed": provision_failed, "purchase": self.job_dict(job),
                }
            return result

    def join(self, body, wallet_id):
        with self.write():
            session = self.current(body.session)
            wallet = self.wallet_row(body.session, wallet_id)
            if wallet:
                return {"address": wallet["address"]}
            invite = self.db.execute("SELECT secret FROM invitations WHERE session=?", (body.session,)).fetchone()
            if not invite or (not (self.public_entry and body.invite is None) and not verify(body.invite, invite[0])):
                raise unauthorized()
            if session["funded"] == session["target"] or time.time() >= session["deadline"]:
                raise HTTPException(409, "This session has closed.")
            count = self.db.execute("SELECT COUNT(*) FROM wallets WHERE session=?", (body.session,)).fetchone()[0]
            if count >= MAX_WALLETS:
                raise HTTPException(429, "All demo wallet slots for this session have been claimed.")
            address = self.chain.wallet(body.session, wallet_id)
            self.db.execute("INSERT INTO wallets(session,identity,address) VALUES (?,?,?)", (body.session, wallet_id, address))
            return {"address": address}

    def invest(self, body, wallet_id):
        with self.write():
            session = self.current(body.session)
            wallet = self.wallet_row(body.session, wallet_id)
            if not wallet:
                raise unauthorized()
            balance = self.chain.snapshot.balances.get(wallet["address"])
            if balance is None:
                raise HTTPException(409, "Your test cash is waiting for on-chain confirmation.")
            jobs = self.db.execute(
                "SELECT * FROM jobs WHERE session=? AND wallet=? AND kind='invest' ORDER BY id",
                (body.session, wallet_id),
            ).fetchall()
            for job in jobs:
                if job["request_id"] == body.request_id:
                    if job["amount"] != body.amount:
                        raise HTTPException(409, "That request already has a different amount.")
                    return self.job_dict(job)
                if job["status"] in ("queued", "pending", "confirmed"):
                    return self.job_dict(job)
            if len(jobs) >= MAX_ATTEMPTS:
                raise HTTPException(409, "This wallet has reached its retry limit.")
            if body.amount > balance[0]:
                raise HTTPException(422, "The contribution exceeds your demo wallet balance.")
            if self.max_contribution is not None and body.amount > self.max_contribution:
                raise HTTPException(422, f"The session limit is {self.max_contribution} CHF-D per investor.")
            if session["deadline"] <= time.time() or self.db.execute(
                "SELECT 1 FROM jobs WHERE kind='open' AND status IN ('queued','pending')"
            ).fetchone():
                raise HTTPException(409, "This session has closed.")
            reserved = self.db.execute(
                "SELECT SUM(amount) FROM jobs WHERE session=? AND kind='invest' AND status IN ('queued','pending')",
                (body.session,),
            ).fetchone()[0] or 0
            if body.amount > session["target"] - session["funded"] - reserved:
                raise HTTPException(409, "The remaining amount changed. Confirm a new quote.")
            self.db.execute("INSERT INTO jobs(kind,session,wallet,request_id,amount) VALUES ('invest',?,?,?,?)",
                            (body.session, wallet_id, body.request_id, body.amount))
            return {"status": "queued", "hash": None, "amount": body.amount}

    def open(self, body):
        if self.chain.chain_id == 421614 and body.target != 20_000:
            raise HTTPException(422, "The public audience loan target is CHF 20,000.")
        if body.seeded >= body.target or body.allocation > body.target:
            raise HTTPException(422, "Seed funding must be below the target. Wallets cannot exceed the target.")
        contribution = min(body.allocation, self.max_contribution or body.allocation)
        if body.target - body.seeded > 200 * contribution:
            raise HTTPException(422, "Set a balance and contribution limit that let 200 visitors reach the target.")
        settings = json.dumps([body.target, body.allocation, body.seeded])
        invitation = digest(body.invite)
        with self.write():
            existing = self.db.execute(
                "SELECT jobs.* FROM invitations JOIN jobs USING(session) WHERE secret=? AND kind='open'", (invitation,)
            ).fetchone()
            if existing:
                if existing["wallet"] != settings:
                    raise HTTPException(409, "That invitation already belongs to a different loan configuration.")
                return {"id": existing["session"], "status": existing["status"]}
            if not self.fresh():
                raise HTTPException(503, "Chain connection is recovering.")
            if self.db.execute("SELECT 1 FROM jobs WHERE status IN ('queued','pending')").fetchone():
                raise HTTPException(409, "Wait for the pending transactions to settle.")
            session_id = "0x" + secrets.token_hex(32)
            self.db.execute("INSERT INTO invitations VALUES (?,?)", (session_id, invitation))
            self.db.execute("INSERT INTO jobs(kind,session,wallet,request_id,amount) VALUES ('open',?,?,?,0)",
                            (session_id, settings, session_id))
        return {"id": session_id, "status": "queued"}

    def presenter(self):
        with self.lock:
            row = self.db.execute("SELECT * FROM jobs WHERE kind='open' ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                return {"opening": None}
            return {"opening": {"id": row["session"], **self.job_dict(row)}}

    def reconcile(self):
        with self.lock:
            checkpoint = self.db.execute("SELECT block,hash FROM checkpoint WHERE id=1").fetchone()
        known_openings = None
        checkpoint_rewound = False
        if checkpoint and self.chain.snapshot is None:
            current_block = self.chain.eth.block_number
            checkpoint_rewound = (current_block < checkpoint["block"] or
                                  self.chain.eth.get_block(checkpoint["block"]).hash != checkpoint["hash"])
            if not checkpoint_rewound:
                with self.lock:
                    known_openings = dict(self.db.execute(
                        "SELECT session,block FROM jobs WHERE kind='open' AND status='confirmed' AND block IS NOT NULL"
                    ).fetchall())
        snapshot = self.chain.read(known_openings)
        rewound = snapshot.rewound or checkpoint_rewound
        with self.lock:
            pending = self.db.execute("SELECT * FROM jobs WHERE status='pending' ORDER BY nonce").fetchall()
            if rewound:
                pending += self.db.execute("SELECT * FROM jobs WHERE block IS NOT NULL").fetchall()
        changes = []
        safe_nonce = self.chain.eth.get_transaction_count(self.chain.signer.address, snapshot.block) if pending else 0
        for job in pending:
            receipt = self.chain.receipt(json.loads(job["variants"])) if job["nonce"] < safe_nonce else None
            if receipt is None or receipt.blockNumber > snapshot.block:
                if job["block"] is not None:
                    changes.append(("pending", job["tx"], None, job["id"]))
                continue
            if receipt.blockHash != self.chain.eth.get_block(receipt.blockNumber).hash:
                continue
            changes.append(("confirmed" if receipt.status == 1 else "failed",
                            Web3.to_hex(receipt.transactionHash), receipt.blockNumber, job["id"]))
        with self.write():
            self.db.executemany("UPDATE jobs SET status=?,tx=?,block=? WHERE id=?", changes)
            if not checkpoint or checkpoint["block"] != snapshot.block or checkpoint["hash"] != snapshot.hash:
                self.db.execute(
                    "INSERT OR REPLACE INTO checkpoint VALUES (1,?,?)", (snapshot.block, bytes(snapshot.hash))
                )
            self.chain.snapshot = snapshot
            snapshot.rewound = False
            self.updated = time.monotonic()
            self.problem = False

    def stage_wallets(self):
        snapshot = self.chain.snapshot
        session = snapshot.session if snapshot else None
        if not session or session["funded"] == session["target"] or time.time() >= session["deadline"]:
            return
        with self.write():
            if self.db.execute("SELECT 1 FROM jobs WHERE kind='open' AND status IN ('queued','pending')").fetchone():
                return
            rows = self.db.execute("""
                SELECT wallets.identity FROM wallets LEFT JOIN jobs ON wallets.provision_job=jobs.id
                WHERE wallets.session=? AND wallets.attempts<2 AND (jobs.id IS NULL OR jobs.status='failed')
                ORDER BY wallets.rowid
            """, (session["id"],)).fetchall()
            for start in range(0, len(rows), PROVISION_BATCH):
                ids = [row["identity"] for row in rows[start:start + PROVISION_BATCH]]
                batch = json.dumps(["0x" + identity for identity in ids])
                job = self.db.execute(
                    "INSERT INTO jobs(kind,session,wallet,request_id,amount) VALUES ('provision',?,?,?,0)",
                    (session["id"], batch, secrets.token_hex(16)),
                ).lastrowid
                self.db.executemany(
                    "UPDATE wallets SET provision_job=?,attempts=attempts+1 WHERE session=? AND identity=?",
                    [(job, session["id"], identity) for identity in ids],
                )

    def broadcast(self):
        with self.lock:
            signed = self.db.execute("SELECT * FROM jobs WHERE status='pending' ORDER BY nonce").fetchall()
            queued = self.db.execute(
                "SELECT * FROM jobs WHERE status='queued' ORDER BY kind='provision', id LIMIT ?", (max(0, PIPELINE - len(signed)),)
            ).fetchall()
        if not signed and not queued:
            return
        eth = self.chain.eth
        sender = self.chain.signer.address
        nonce = eth.get_transaction_count(sender, "pending")
        for job in signed:
            if job["nonce"] > nonce:
                return
            # A fresh known pending nonce is enough to keep the pipeline moving.
            if job["nonce"] < nonce and time.time() - job["sent"] < 20:
                continue
            if job["nonce"] < nonce and self.chain.receipt(json.loads(job["variants"])):
                continue
            if time.time() - job["sent"] < 1:
                return
            if not self.send(job, job["nonce"]):
                return
            nonce = max(nonce, job["nonce"] + 1)
        for job in queued:
            if not self.send(job, nonce):
                break
            with self.lock:
                if self.db.execute("SELECT nonce FROM jobs WHERE id=?", (job["id"],)).fetchone()[0] is not None:
                    nonce += 1

    def send(self, job, nonce):
        variants = json.loads(job["variants"])
        if variants and time.time() - job["fee"] >= 20 and len(variants) < 4:
            try:
                variants.append(self.chain.sign(job, nonce, variants[-1]))
            except RuntimeError:
                pass  # Re-broadcast the already authorized transaction at its original cap.
        if not variants:
            try:
                variants.append(self.chain.sign(job, nonce))
            except ContractLogicError:
                with self.write():
                    self.db.execute("UPDATE jobs SET status='failed' WHERE id=?", (job["id"],))
                return True
        tx = variants[-1]
        now = time.time()
        # Commit signed bytes and nonce before any network call. A crash can only resend these bytes.
        with self.write():
            self.db.execute(
                "UPDATE jobs SET nonce=?,variants=?,tx=?,status='pending',sent=?,fee=? WHERE id=?",
                (nonce, json.dumps(variants), tx["hash"], now,
                 now if len(variants) != len(json.loads(job["variants"])) else job["fee"], job["id"]),
            )
        try:
            if Web3.to_hex(self.chain.eth.send_raw_transaction(tx["raw"])) != tx["hash"]:
                raise RuntimeError("RPC hash differs from locally signed transaction")
        except Exception:
            # A timeout is ambiguous. Continue only if the node recognizes a signed variant.
            if self.chain.receipt(variants) is None:
                for variant in reversed(variants):
                    try:
                        self.chain.eth.get_transaction(variant["hash"])
                    except TransactionNotFound:
                        continue
                    break
                else:
                    raise
        return True


def identity(authorization, required=False):
    token = authorization[7:] if authorization and authorization.startswith("Bearer ") else None
    if token and SECRET.fullmatch(token):
        return digest(token)
    if required:
        raise unauthorized()
    return None


class DemoHttpLimits:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        if scope["method"] == "POST":
            size = Headers(scope=scope).get("content-length", "")
            if not size.isdecimal() or len(size) > 4 or int(size) > 2048:
                response = JSONResponse({"detail": "Request body exceeds the demo limit."}, status_code=413)
                return await response(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        return await self.app(scope, receive, send_with_headers)


def create_app(runtime, origins):
    @asynccontextmanager
    async def lifespan(_app):
        async def worker():
            while True:
                try:
                    await asyncio.to_thread(runtime.reconcile)
                    await asyncio.to_thread(runtime.stage_wallets)
                    await asyncio.to_thread(runtime.broadcast)
                    await asyncio.sleep(.35)
                except Exception as exc:
                    runtime.problem = True
                    if runtime.chain.chain_id == 31337:
                        LOG.warning("Local audience chain work will retry", exc_info=True)
                    else:
                        LOG.warning("Audience chain work will retry (%s)", type(exc).__name__)
                    await asyncio.sleep(2)

        work = asyncio.create_task(worker())
        try:
            yield
        finally:
            work.cancel()
            try:
                await work
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="AgentConnect Audience API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                       allow_headers=["Authorization", "Content-Type"], max_age=600)

    app.add_middleware(DemoHttpLimits)

    @app.get("/v1/state")
    async def state(ledger: str = "", authorization: str | None = Header(default=None)):
        return runtime.state(identity(authorization), ledger)

    @app.post("/v1/wallet")
    async def wallet(body: Join, authorization: str | None = Header(default=None)):
        return runtime.join(body, identity(authorization, required=True))

    @app.post("/v1/invest", status_code=202)
    async def invest(body: Purchase, authorization: str | None = Header(default=None)):
        return runtime.invest(body, identity(authorization, required=True))

    def admin(authorization):
        token = authorization[7:] if authorization and authorization.startswith("Bearer ") else None
        if not verify(token, runtime.admin):
            raise HTTPException(401, "Enter the presenter access token.")

    @app.get("/v1/presenter")
    async def presenter(authorization: str | None = Header(default=None)):
        admin(authorization)
        return runtime.presenter()

    @app.post("/v1/presenter/session", status_code=202)
    async def open_session(body: OpenSession, authorization: str | None = Header(default=None)):
        admin(authorization)
        return runtime.open(body)

    return app


def server_secret(name):
    path = os.getenv(name + "_FILE")
    if path:
        secret_file = Path(path)
        if not secret_file.is_file() or secret_file.is_symlink() or secret_file.stat().st_mode & 0o077:
            raise ValueError(f"{name}_FILE must point to a private regular file")
        return secret_file.read_text().strip()
    return os.environ[name]


def application():
    os.umask(0o077)
    db = os.environ["AUDIENCE_DB"]
    # Process lock protects the nonce journal and remains owned for the process lifetime.
    lock = open(db + ".lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    chain = Chain(os.environ["AUDIENCE_RPC"], json.loads(Path(os.environ["AUDIENCE_DEPLOYMENT"]).read_text()),
                  json.loads(Path(os.environ["AUDIENCE_ARTIFACT"]).read_text()), server_secret("AUDIENCE_RELAYER_KEY"),
                  os.getenv("AUDIENCE_LOCAL") == "1")
    maximum = os.getenv("AUDIENCE_MAX_CONTRIBUTION")
    runtime = Runtime(chain, db, server_secret("AUDIENCE_ADMIN_TOKEN"), int(maximum) if maximum else None,
                      public_entry=os.getenv("AUDIENCE_OPEN_ENTRY", "1") == "1")
    origins = os.environ["AUDIENCE_ORIGINS"].split(",")
    app = create_app(runtime, origins)
    if web_root := os.getenv("AUDIENCE_WEB_ROOT"):
        app.mount("/projects/AgentConnect", StaticFiles(directory=web_root, html=True), name="agentconnect")

        @app.get("/")
        async def home():
            return RedirectResponse("/projects/AgentConnect/demo/")

    app.state.process_lock = lock
    return app

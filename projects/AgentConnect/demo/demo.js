import {api, el, format, isSepolia, pause, randomHex, renderEvents, renderLoan, transactionLink} from "./shared.js";

const walletKey = "agentconnect-audience-wallet-v1";
const inviteKey = "agentconnect-audience-invite-v1";
const purchaseKey = "agentconnect-audience-purchase-v1";

const store = {
  get(key) { try { return localStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { localStorage.setItem(key, value); } catch {} },
  remove(key) { try { localStorage.removeItem(key); } catch {} },
};
let token = store.get(walletKey);
if (!/^[a-f0-9]{64}$/.test(token || "")) {
  token = randomHex(32);
  store.set(walletKey, token);
}

const fragment = new URLSearchParams(location.hash.slice(1));
const code = fragment.get("join");
if (code && /^[a-f0-9]{64}$/.test(code)) {
  store.set(inviteKey, code);
  history.replaceState(null, "", location.pathname + location.search);
}
const invite = code || store.get(inviteKey);

let state;
let stage = "idle";
let flow = 0;
let message = "";
let ledger = "";
let known = new Set();
let sessionId;
let joined = false;
let lastJoin = 0;
let sending = false;
let successKey;
let formTouched = false;
let purchaseRequest;
try { purchaseRequest = JSON.parse(store.get(purchaseKey)); } catch {}

const action = el("action");
const amountField = el("amount");
const checks = [...el("checks").children];
amountField.addEventListener("input", () => { formTouched = true; });

function show(text) {
  if (el("message").textContent !== text) el("message").textContent = text;
}

function available() {
  return Math.min(state.session.available, state.wallet.balance ?? 0);
}

function render() {
  const {session, wallet, online} = state;
  renderLoan(state);
  known = renderEvents(state, known);
  ledger = state.ledger;
  el("network").textContent = `${isSepolia(state) ? "Arbitrum Sepolia" : "Local Anvil"} · Test digital cash`;
  const purchase = wallet?.purchase;
  const pending = purchase?.status === "queued" || purchase?.status === "pending";
  const confirmed = purchase?.status === "confirmed" && wallet.tokens > 0;
  const failed = purchase?.status === "failed";
  const txHash = (confirmed || pending || failed) && purchase?.hash;
  const receipt = txHash && isSepolia(state) && transactionLink(txHash);
  const closed = !session || session.expired || session.closing || session.target === session.funded;
  const revealSettlement = confirmed && successKey !== purchase.hash;
  el("balance").textContent = wallet?.provisioned ? format(wallet.balance) + " CHF-D" : "—";
  el("tokens").textContent = wallet?.provisioned ? format(wallet.tokens) : "—";
  el("wallet-address").hidden = !wallet;
  el("wallet-address").textContent = wallet?.address || "";
  el("wallet-note").textContent = wallet?.provisioned
    ? "Arbitrum test wallet · Confirmed on-chain balances"
    : "Your wallet opens automatically from the event link.";
  el("transaction").hidden = !txHash;
  el("transaction-label").textContent = confirmed ? "✓ Confirmed on-chain" : failed ? "Transaction reverted" : "Awaiting confirmation";
  el("transaction-hash").textContent = txHash || "";
  el("receipt").hidden = !receipt;
  if (receipt) el("receipt").href = receipt;
  if (!confirmed) el("settlement").hidden = true;

  el("matching").hidden = stage === "idle" || pending || confirmed;
  el("guardian").hidden = stage !== "guardian" && stage !== "quote";
  const quote = stage === "quote" && !confirmed && !pending;
  el("quote").hidden = !quote;
  const limit = wallet && session ? available() : 0;
  amountField.max = String(limit);
  if (quote && !formTouched) amountField.value = limit > 0 ? String(limit) : "";

  action.hidden = !wallet?.provisioned || pending || confirmed || closed || stage === "matching" || stage === "guardian";
  action.disabled = sending || !online || limit <= 0;
  action.textContent = quote ? "Confirm investment" : "Find my match";
  el("action-panel").classList.toggle("confirmed", confirmed);
  if (confirmed) {
    show(`✓ Investment confirmed · ${format(wallet.tokens)} participation units received.`);
    if (revealSettlement) {
      successKey = purchase.hash;
      el("action-panel").classList.add("success");
      el("cash-moved").textContent = `−${format(purchase.amount)} CHF-D`;
      el("tokens-moved").textContent = `+${format(wallet.tokens)} loan units`;
      el("settlement").hidden = false;
      el("settlement").classList.add("settled");
      el("balance").classList.add("cash-updated");
      el("tokens").classList.add("tokens-updated");
      if (session.funded < session.target) {
        el("settlement").scrollIntoView({block: "nearest",
          behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
      }
    }
  } else if (pending || sending) {
    show(purchase?.status === "pending"
      ? "Transaction pending. Waiting for the chain to confirm…"
      : "Investment queued. You can refresh while the transaction settles.");
  } else if (message) {
    show(message);
  } else if (!online) {
    show("Reconnecting to the live demo…");
  } else if (!session) {
    show("Waiting for the presenter to open the demo.");
  } else if (session.funded === session.target) {
    show("Sarah’s education loan is fully funded.");
  } else if (closed) {
    show("This session is closed for new investments.");
  } else if (!wallet) {
    show(invite ? "Opening your demo wallet…" : "Watching live. Open the event link to participate.");
  } else if (!wallet.provisioned) {
    show(wallet.provisionFailed ? "Wallet funding could not be confirmed. Ask the presenter for help."
      : "Funding your unique demo wallet on-chain…");
  } else if (failed) {
    show("The investment did not complete. Your demo balance is available for retry.");
  } else if (!limit) {
    show("The remaining funding is reserved by pending contributions.");
  } else if (quote) {
    show("Review your contribution. Confirm to submit an on-chain testnet transaction.");
  } else {
    show("Find a loan for your demo investment.");
  }
}

function useState(next) {
  if (sessionId !== next.session?.id) {
    ++flow;
    stage = "idle";
    joined = false;
    lastJoin = 0;
    message = "";
    successKey = undefined;
    el("action-panel").classList.remove("success");
    el("settlement").classList.remove("settled");
    el("balance").classList.remove("cash-updated");
    el("tokens").classList.remove("tokens-updated");
    sessionId = next.session?.id;
  }
  state = next;
  render();
}

function resetSteps() {
  const text = document.createTextNode(" Reviewing the loan opportunity…");
  const spinner = document.createElement("span");
  spinner.className = "spinner";
  spinner.setAttribute("aria-hidden", "true");
  el("recommendation").replaceChildren(spinner, text);
  checks.forEach(check => check.classList.remove("passed"));
}

async function match() {
  const thisFlow = ++flow;
  formTouched = false;
  message = "";
  stage = "matching";
  resetSteps();
  render();
  await pause(750);
  if (thisFlow !== flow) return;
  el("recommendation").textContent = "Recommended · Sarah’s education loan";
  stage = "guardian";
  render();
  for (const check of checks) {
    await pause(260);
    if (thisFlow !== flow) return;
    check.classList.add("passed");
  }
  stage = "quote";
  render();
  amountField.focus({preventScroll: true});
}

async function confirm() {
  if (!el("quote").reportValidity()) return;
  const amount = Number(amountField.value);
  const sid = sessionId;
  if (!purchaseRequest || purchaseRequest.session !== sid || purchaseRequest.amount !== amount) {
    purchaseRequest = {session: sid, request_id: randomHex(16), amount};
    store.set(purchaseKey, JSON.stringify(purchaseRequest));
  }
  sending = true;
  message = "";
  render();
  try {
    const purchase = await api("/v1/invest", token, purchaseRequest);
    if (sessionId === sid) {
      store.remove(purchaseKey);
      purchaseRequest = null;
      stage = "idle";
      // A fast poll may already have confirmed the purchase.
      if (state.wallet && state.wallet.purchase?.status !== "confirmed") state.wallet.purchase = purchase;
    }
  } catch (error) {
    if (sessionId === sid) {
      message = error.status ? error.message : "Connection interrupted. Tap confirm again to check the same request.";
      if (error.status && error.status < 500) {
        store.remove(purchaseKey);
        purchaseRequest = null;
        formTouched = false;
      }
    }
  } finally {
    sending = false;
    render();
  }
}

action.addEventListener("click", () => {
  if (stage === "quote") void confirm();
  else void match();
});
el("quote").addEventListener("submit", event => { event.preventDefault(); if (!action.disabled) void confirm(); });

async function poll() {
  try {
    const next = await api("/v1/state?ledger=" + encodeURIComponent(ledger), token);
    useState(next);
    const session = next.session;
    if (session && !session.expired && session.funded < session.target && invite && !next.wallet && next.online &&
        !joined && Date.now() - lastJoin > 5000) {
      lastJoin = Date.now();
      try {
        await api("/v1/wallet", token, {session: session.id, invite});
        joined = true;
      } catch (error) {
        message = error.status ? error.message : "";
        if (error.status === 401 || error.status === 429) joined = true;
        render();
      }
    }
  } catch {
    if (state) {
      state.online = false;
      render();
    } else {
      el("connection").textContent = "Reconnecting…";
      show("Waiting for the live demo service.");
    }
  } finally {
    setTimeout(poll, document.hidden ? 3000 : 950 + Math.random() * 300);
  }
}

void poll();

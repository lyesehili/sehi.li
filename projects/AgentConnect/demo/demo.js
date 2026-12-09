import {api, el, format, isSepolia, pause, randomHex, renderEvents, renderLoan, transactionLink} from "./shared.js?v=chf500";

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
const search = el("search");
const selectLoan = el("select-loan");
const insufficientFunds = "Not enough money in your wallet.";
const shareFormat = new Intl.NumberFormat("en-CH", {style: "percent", maximumFractionDigits: 3});
const checks = [...el("checks").children];
amountField.addEventListener("input", () => {
  formTouched = true;
  renderShare();
});

function renderShare() {
  const amount = amountField.valueAsNumber;
  const {wallet, session} = state;
  const error = amount > wallet.balance ? insufficientFunds : "";
  amountField.setCustomValidity(error);
  const feedback = el("amount-error");
  feedback.textContent = error;
  feedback.hidden = !error;
  amountField.setAttribute("aria-invalid", String(Boolean(error)));
  el("contribution-share").textContent = amountField.validity.valid
    ? `CHF ${format(amount)} invested · ${shareFormat.format(amount / session.target)} of the loan`
    : "";
}

function show(text) {
  if (el("message").textContent !== text) el("message").textContent = text;
}

function available() {
  return Math.min(state.session.available, state.session.maxContribution ?? Infinity, state.wallet.balance ?? 0);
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
  const revealed = ["result", "guardian", "quote"].includes(stage) || pending || confirmed || failed;
  el("loan").hidden = !revealed;
  el("activity").hidden = !revealed;
  const closed = !session || session.expired || session.closing || session.target === session.funded;
  const revealSettlement = confirmed && successKey !== purchase.hash;
  el("balance").textContent = wallet?.provisioned ? `CHF ${format(wallet.balance)}` : "—";
  el("tokens").textContent = wallet?.provisioned ? `CHF ${format(wallet.tokens)}` : "—";
  el("wallet-address").hidden = !wallet;
  el("wallet-address").textContent = wallet?.address || "";
  el("wallet-note").textContent = wallet?.provisioned
    ? "Test wallet · Confirmed on-chain balances"
    : "Your wallet opens automatically when the session starts.";
  el("transaction").hidden = !txHash && !pending && !sending;
  el("transaction-label").textContent = confirmed ? "✓ Confirmed on-chain" : failed ? "Transaction reverted" : txHash ? "Awaiting confirmation" : "Queued for submission";
  el("transaction-hash").textContent = txHash || "";
  el("receipt").hidden = !receipt;
  if (receipt) el("receipt").href = receipt;
  if (!confirmed) el("settlement").hidden = true;

  el("matching").hidden = stage !== "matching";
  search.hidden = stage !== "idle" || revealed;
  search.disabled = !session || !online || !(state.publicEntry || invite) || session.expired || session.closing;
  selectLoan.hidden = stage !== "result";
  selectLoan.disabled = !wallet?.provisioned || closed || !online;
  el("selected-loan").hidden = !selectLoan.hidden;
  el("guardian").hidden = stage !== "guardian" && stage !== "quote";
  const quote = stage === "quote" && !confirmed && !pending;
  el("quote").hidden = !quote;
  const limit = wallet && session ? available() : 0;
  amountField.max = String(limit);
  if (quote) {
    if (!formTouched) amountField.value = limit > 0 ? String(limit) : "";
    el("contribution-limit").textContent = `Available to invest · up to CHF ${format(limit)}`;
    renderShare();
  }

  action.hidden = (!quote && !failed) || pending || confirmed || closed;
  action.disabled = sending || !online || closed || limit <= 0;
  action.textContent = failed && !quote ? "Try again" : "Confirm investment";
  el("message").classList.toggle("receipt", confirmed);
  if (confirmed) {
    show(`✓ Investment confirmed · CHF ${format(wallet.tokens)} invested · ${shareFormat.format(wallet.tokens / session.target)} of the loan.`);
    if (revealSettlement) {
      successKey = purchase.hash;
      el("action-panel").classList.add("success");
      el("cash-moved").textContent = `−CHF ${format(purchase.amount)} from your wallet`;
      el("tokens-moved").textContent = `CHF ${format(wallet.tokens)} invested`;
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
    show(state.publicEntry || invite ? "Opening your demo wallet…" : "Open the event link to participate.");
  } else if (!wallet.provisioned) {
    show(wallet.provisionFailed ? "Wallet funding could not be confirmed. Ask the presenter for help."
      : "Funding your unique demo wallet on-chain…");
  } else if (failed) {
    show("The investment did not complete. Your demo balance is available for retry.");
  } else if (!limit) {
    show("The remaining funding is reserved by pending contributions.");
  } else if (stage === "result") {
    show("Select the loan to invest.");
  } else {
    show("");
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

async function match() {
  const thisFlow = ++flow;
  message = "";
  stage = "matching";
  render();
  await pause(380);
  if (thisFlow !== flow) return;
  stage = "result";
  render();
  selectLoan.focus({preventScroll: true});
}

async function select() {
  const thisFlow = ++flow;
  formTouched = false;
  message = "";
  checks.forEach(check => check.classList.remove("passed"));
  stage = "guardian";
  render();
  for (const check of checks) {
    await pause(130);
    if (thisFlow !== flow) return;
    check.classList.add("passed");
  }
  stage = "quote";
  render();
  action.focus({preventScroll: true});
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

search.addEventListener("click", () => void match());
selectLoan.addEventListener("click", () => void select());
el("dismiss-celebration").addEventListener("click", () => el("celebration").close());
action.addEventListener("click", () => {
  if (stage === "quote") void confirm();
  else void select();
});
el("quote").addEventListener("submit", event => { event.preventDefault(); if (!action.disabled) void confirm(); });

async function poll() {
  try {
    const next = await api("/v1/state?ledger=" + encodeURIComponent(ledger), token);
    useState(next);
    const session = next.session;
    if (session && !session.expired && !session.closing && session.funded < session.target && (next.publicEntry || invite) && !next.wallet && next.online &&
        !joined && Date.now() - lastJoin > 5000) {
      lastJoin = Date.now();
      try {
        await api("/v1/wallet", token, {session: session.id, ...(next.publicEntry ? {} : {invite})});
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

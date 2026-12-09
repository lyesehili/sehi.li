import {api, el, randomHex, renderEvents, renderLoan} from "../shared.js?v=blockchain";

let admin;
let ledger = "";
let known = new Set();
let opening;
let posting = false;
let newEvent;
let draft;
const inviteKey = "agentconnect-current-invite";
const status = el("session-status");
el("dismiss-celebration").addEventListener("click", () => el("celebration").close());
try { newEvent = JSON.parse(sessionStorage.getItem(inviteKey)); } catch {}

el("signin").addEventListener("submit", async event => {
  event.preventDefault();
  const access = el("access");
  const input = access.value.trim();
  el("login-status").textContent = "Checking access…";
  try {
    await api("/v1/presenter", input);
    admin = input;
    access.value = "";
    el("login").hidden = true;
    el("controls").hidden = false;
    el("screen").hidden = false;
    void poll();
  } catch (error) {
    el("login-status").textContent = error.status ? error.message : "Presenter service is unavailable.";
  }
});

el("new-session").addEventListener("submit", async event => {
  event.preventDefault();
  if (posting) return;
  posting = true;
  el("open-session").disabled = true;
  const values = {
    target: el("goal").valueAsNumber, allocation: el("allocation").valueAsNumber,
    seeded: el("seed-funding").valueAsNumber,
  };
  if (!draft || Object.keys(values).some(key => draft[key] !== values[key])) {
    draft = {...values, invite: randomHex(32)};
  }
  try {
    opening = await api("/v1/presenter/session", admin, draft);
    newEvent = {id: opening.id, invite: draft.invite};
    draft = undefined;
    try { sessionStorage.setItem(inviteKey, JSON.stringify(newEvent)); } catch {}
    status.textContent = "Opening a fresh loan on-chain…";
    el("invitation").hidden = true;
  } catch (error) {
    status.textContent = error.status ? error.message : "Connection interrupted. Submit again to recover this opening request.";
    if (error.status && error.status < 500) draft = undefined;
    el("open-session").disabled = false;
  } finally {
    posting = false;
  }
});

el("copy-link").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(el("audience-link").href);
    el("copy-link").textContent = "Link copied";
  } catch {
    status.textContent = "Use the audience link to share the session.";
  }
});

async function poll() {
  if (!admin) return;
  try {
    const [presenter, state] = await Promise.all([
      api("/v1/presenter", admin), api("/v1/state?ledger=" + encodeURIComponent(ledger)),
    ]);
    if (state.chainId === 421614) {
      el("goal").readOnly = true;
      el("goal").value = "20000";
    }
    renderLoan(state);
    known = renderEvents(state, known);
    ledger = state.ledger;
    opening = presenter.opening;
    const pending = ["pending", "queued"].includes(opening?.status);
    el("open-session").disabled = posting || (pending && !draft) || !state.online;
    if (pending) status.textContent = "Opening a fresh loan on-chain…";
    else if (opening?.status === "failed") status.textContent = "Session creation failed. You can start again.";
    else if (state.session && status.textContent === "Opening a fresh loan on-chain…") {
      status.textContent = `Loan #${state.session.loanId} is open.`;
    }
    const session = state.session;
    const active = state.online && session && !session.expired && !pending &&
      (state.publicEntry || session.id === newEvent?.id);
    el("invitation").hidden = !active;
    if (active) {
      const audience = state.publicEntry
        ? new URL("https://sehi.li/projects/AgentConnect/demo/")
        : new URL("../", location.href);
      if (!state.publicEntry) audience.hash = new URLSearchParams({join: newEvent.invite});
      el("audience-link").href = audience;
    }
  } catch (error) {
    el("connection").classList.remove("live");
    el("connection").textContent = "Reconnecting…";
    if (error.status === 401) {
      admin = null;
      el("login").hidden = false;
      el("controls").hidden = true;
      el("screen").hidden = true;
    }
  } finally {
    if (admin) setTimeout(poll, 1150);
  }
}

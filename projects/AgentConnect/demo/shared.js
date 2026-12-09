import {getApiBase, forgetApiBase} from "./config.js?v=same-page";

export const number = new Intl.NumberFormat("en-CH");
export const format = amount => number.format(amount).replaceAll("’", ",").replaceAll("'", ",");
export const el = id => document.getElementById(id);
export const randomHex = size => Array.from(crypto.getRandomValues(new Uint8Array(size)),
  byte => byte.toString(16).padStart(2, "0")).join("");
export const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
export const isSepolia = state => state.chainId === 421614;

export async function api(path, token, body) {
  const headers = {};
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 6500);
  try {
    const base = await getApiBase(controller.signal);
    let response;
    try {
      response = await fetch(base + path, {
        method: body ? "POST" : "GET", headers, credentials: "omit", referrerPolicy: "no-referrer", redirect: "error",
        body: body && JSON.stringify(body), signal: controller.signal,
      });
    } catch (error) {
      forgetApiBase();
      throw error;
    }
    if ([502, 503, 504, 530].includes(response.status)) forgetApiBase();
    if (!response.ok) {
      const {detail} = await response.json().catch(() => ({}));
      throw Object.assign(new Error(typeof detail === "string" ? detail : "The demo service is unavailable."), {
        status: response.status,
      });
    }
    return await response.json();
  } finally {
    clearTimeout(timer);
  }
}

export function transactionLink(hash) {
  return /^0x[a-f0-9]{64}$/i.test(hash || "") ? `https://sepolia.arbiscan.io/tx/${hash}` : null;
}

let revealTimer;
let celebrationSession;

export function renderLoan(state) {
  const {session} = state;
  el("connection").textContent = state.online ? "Live" : "Reconnecting…";
  el("connection").classList.toggle("live", state.online);
  if (!session) return;
  const percent = Math.floor(100 * session.funded / session.target);
  el("funded").textContent = `CHF ${format(session.funded)}`;
  el("target").textContent = `of CHF ${format(session.target)}`;
  el("percent").textContent = `${percent}%`;
  el("investors").textContent = `${format(session.investors)} ${session.investors === 1 ? "investor" : "investors"}`;
  el("progress").max = session.target;
  el("progress").value = session.funded;
  el("seeded").hidden = !session.seeded;
  el("seeded").textContent = `Pre-seeded CHF ${format(session.seeded)}`;
  document.querySelectorAll(".network-name").forEach(node => {
    node.textContent = isSepolia(state) ? "Arbitrum Sepolia" : "local Anvil";
  });
  const complete = session.funded === session.target;
  const celebration = el("celebration");
  if (!complete || celebrationSession !== session.id) {
    clearTimeout(revealTimer);
    revealTimer = undefined;
    if (celebration.open) celebration.close();
    celebration.hidden = true;
    celebrationSession = session.id;
  }
  if (complete && celebration.hidden && revealTimer === undefined) {
    const reveal = () => {
      revealTimer = undefined;
      celebration.hidden = false;
      celebrate(celebration);
      if (celebration.showModal) celebration.showModal();
      else celebration.scrollIntoView({behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
    };
    const delay = (session.celebrateAt - state.serverTime) * 1000;
    if (delay > 0) revealTimer = setTimeout(reveal, delay);
    else reveal();
  }
}

function celebrate(celebration) {
  if (!celebration.animate || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const confetti = document.createElement("div");
  confetti.className = "confetti";
  confetti.setAttribute("aria-hidden", "true");
  celebration.append(confetti);
  const motions = [];
  for (let i = 0; i < 70; i++) {
    const piece = document.createElement("i");
    const side = i % 2 ? 1 : -1;
    const travel = 28 + Math.random() * 280;
    piece.style.left = side === 1 ? "10%" : "90%";
    piece.style.top = "30%";
    confetti.append(piece);
    const spin = 160 + Math.random() * 520;
    motions.push(piece.animate([
      {transform: "translate(0,0)", opacity: 0},
      {transform: `translate(${side * travel * .7}px,-${50 + Math.random() * 130}px) rotate(${side * spin / 2}deg)`, opacity: 1, offset: .29},
      {transform: `translate(${side * travel}px,${150 + Math.random() * 300}px) rotate(${side * spin}deg)`, opacity: 0},
    ], {duration: 1550 + Math.random() * 1800, delay: Math.random() * 360, fill: "both"}).finished);
  }
  Promise.allSettled(motions).then(() => confetti.remove());
}

const eventId = event => event.hash + ":" + event.index;
const shortHash = hash => hash.slice(0, 10) + "…" + hash.slice(-6);

export function renderEvents(state, known) {
  if (!state.events) return known;
  const events = state.events;
  const ids = new Set(events.map(eventId));
  if (known.size === ids.size && [...ids].every(id => known.has(id))) return known;
  const rail = el("chain");
  const feed = el("feed");
  const existing = new Map(Array.from(rail.children, block => [block.eventId, block]));
  let additions = 0;
  for (const event of events) {
    const id = eventId(event);
    if (existing.has(id)) continue;
    const block = document.createElement("div");
    block.eventId = id;
    block.className = "block";
    if (event.seeded) block.classList.add("seed-block");
    if (!known.has(id)) {
      block.classList.add("new-block");
      if (block.style) block.style.animationDelay = Math.min(420, additions * 48) + "ms";
      additions++;
    }
    const amount = document.createElement("span");
    amount.textContent = `+${format(event.amount)}`;
    const blockRef = document.createElement("code");
    blockRef.textContent = event.block === undefined ? "CHF-D" : `#${event.block}`;
    block.title = event.hash;
    block.append(amount, blockRef);
    existing.set(id, block);
    rail.append(block);
  }
  for (const [id, block] of existing) {
    if (!ids.has(id)) block.remove?.();
  }
  // A chain reorg can insert a replacement at an earlier position.
  if ([...known].some(id => !ids.has(id))) rail.replaceChildren(...events.map(event => existing.get(eventId(event))));
  if (additions && rail.parentElement) {
    rail.parentElement.scrollTo({left: rail.scrollWidth,
      behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
  }
  el("no-events").hidden = Boolean(events.length);
  feed.replaceChildren(...events.slice().reverse().map(event => {
    const row = document.createElement("li");
    if (!known.has(eventId(event))) row.classList.add("recent");
    const check = document.createElement("span");
    check.className = "check";
    check.textContent = "✓";
    const details = document.createElement("div");
    const label = document.createElement("strong");
    label.textContent = event.seeded ? "Pre-seeded funding" : "Investment confirmed";
    const href = isSepolia(state) && transactionLink(event.hash);
    const hash = document.createElement(href ? "a" : "code");
    if (href) {
      hash.href = href;
      hash.target = "_blank";
      hash.rel = "noopener noreferrer";
    }
    hash.textContent = shortHash(event.hash);
    hash.title = event.hash;
    const amount = document.createElement("b");
    amount.textContent = `+${format(event.amount)}`;
    details.append(label, hash);
    row.append(check, details, amount);
    return row;
  }));
  return ids;
}

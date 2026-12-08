import assert from "node:assert/strict";

class Element {
  children = [];
  hidden = true;
  textContent = "";
  classList = {add() {}, toggle() {}};
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  focus() { this.focused = true; }
  scrollIntoView() { this.scrolled = true; }
}

const elements = new Map();
globalThis.location = new URL("http://localhost:8000/projects/AgentConnect/demo/");
globalThis.matchMedia = () => ({matches: true});
globalThis.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  },
  querySelectorAll() { return []; },
  createElement() { return new Element(); },
};

const {renderLoan, renderEvents, el} = await import("../projects/AgentConnect/demo/shared.js");
const state = {
  online: true,
  chainId: 421614,
  session: {target: 20_000, funded: 19_901, investors: 199, seeded: 1},
  events: [],
};
renderLoan(state);
assert.equal(el("percent").textContent, "99%");
assert.equal(el("seeded").textContent, "Pre-seeded CHF 1");
assert.ok(el("celebration").hidden);

state.session.funded = 20_000;
state.session.investors = 200;
const hash = "0x" + "a".repeat(64);
state.events = [{hash, amount: 99, seeded: false, index: 4}];
renderLoan(state);
const ledger = renderEvents(state, new Set());
assert.equal(el("percent").textContent, "100%");
assert.equal(el("investors").textContent, "200 investors");
assert.ok(!el("celebration").hidden && el("celebration").scrolled);
assert.equal(el("feed").children[0].children[1].children[1].href, "https://sepolia.arbiscan.io/tx/" + hash);
assert.equal(el("chain").children.length, 1);
assert.equal(renderEvents({...state, events: null}, ledger), ledger);

state.session.funded = 0;
state.session.investors = 0;
state.session.seeded = 0;
state.events = [];
renderLoan(state);
renderEvents(state, ledger);
assert.ok(el("celebration").hidden && el("seeded").hidden);
assert.equal(el("chain").children.length, 0);
console.log("Live progress, event links, celebration and fresh-session UI passed.");

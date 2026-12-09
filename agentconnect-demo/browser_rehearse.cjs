/* Run against disposable Anvil or an approved Sepolia rehearsal. Requires Playwright. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const playwright = require("playwright");

const audience = process.env.AUDIENCE_TEST_URL || "http://localhost:8000/projects/AgentConnect/demo/";
const admin = fs.readFileSync(process.env.AUDIENCE_TEST_PRESENTER_FILE, "utf8").trim();
const onSepolia = new URL(audience).protocol === "https:" || process.env.AUDIENCE_TEST_SEPOLIA === "1";
const browserArgs = process.env.AUDIENCE_TEST_CHROMIUM_DNS
  ? [`--host-resolver-rules=${process.env.AUDIENCE_TEST_CHROMIUM_DNS}`] : [];
const mode = process.env.AUDIENCE_TEST_BROWSER || "chromium";
const engine = playwright[mode];
const phone = mode === "webkit" ? "iPhone 13" : "Pixel 7";

async function main() {
  const browser = await engine.launch({args: browserArgs});
  const errors = [];
  try {
    const presenter = await browser.newPage();
    const view = (page, id) => page.locator("#" + id);
    const watch = page => page.on("pageerror", error => errors.push(error.message));
    watch(presenter);
    await presenter.goto(audience + "presenter/");
    assert(await view(presenter, "controls").isHidden());
    await view(presenter, "access").fill("0".repeat(64));
    await presenter.getByRole("button", {name: "Unlock presenter view"}).click();
    await presenter.getByText("Enter the presenter access token.").waitFor();
    await view(presenter, "access").fill(admin);
    const firstState = presenter.waitForResponse(response => new URL(response.url()).pathname === "/v1/state" && response.ok());
    await presenter.getByRole("button", {name: "Unlock presenter view"}).click();
    await view(presenter, "controls").waitFor();
    const {session: previous} = await (await firstState).json();
    if (previous && previous.funded === previous.target) {
      await presenter.getByRole("button", {name: "Back to the demo"}).click();
    }
    await view(presenter, "allocation").fill("500");
    await view(presenter, "seed-funding").fill("19000");
    await view(presenter, "open-session").click();
    await presenter.getByText(/Loan #\d+ is open\./).waitFor({timeout: 90000});
    await view(presenter, "audience-link").waitFor({timeout: 90000});
    const url = await view(presenter, "audience-link").getAttribute("href");
    assert(url === audience || url.startsWith(audience + "#join="));

    const contexts = await Promise.all([phone, mode === "webkit" ? phone : "iPhone 13"].map(device => browser.newContext(playwright.devices[device])));
    const phones = await Promise.all(contexts.map(async context => {
      const page = await context.newPage();
      watch(page);
      await page.goto(url);
      await page.getByText("CHF 500", {exact: true}).waitFor({timeout: 90000});
      assert(!(await page.locator("body").innerText()).match(/Alpine Ore|Birch|Summit|Marketplace/i));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      return page;
    }));
    const wallets = await Promise.all(phones.map(page => view(page, "wallet-address").innerText()));
    assert.notEqual(wallets[0], wallets[1]);
    await phones[0].reload();
    await phones[0].getByText("CHF 500", {exact: true}).waitFor();
    assert.equal(await view(phones[0], "wallet-address").innerText(), wallets[0]);

    const buy = async (page, observeSharedFunding = false) => {
      assert(await view(page, "loan").isHidden());
      assert(await view(page, "activity").isHidden());
      const start = Date.now();
      await page.getByRole("button", {name: "Search for matching loans"}).click();
      if (observeSharedFunding) {
        await page.getByText("1 investor", {exact: true}).waitFor();
        assert.equal(await page.locator("#chain .block").count(), 2);
      }
      await page.getByRole("heading", {name: "Sarah’s education loan"}).waitFor();
      await page.getByText("Guardian Rail", {exact: true}).waitFor();
      const confirmation = page.getByRole("button", {name: "Confirm investment"});
      await confirmation.waitFor();
      assert.equal(await page.locator("#checks li").count(), 8);
      assert.equal(await page.locator("#checks .passed").count(), 6);
      await view(page, "amount").fill("501");
      await page.getByText("Not enough money in your wallet.", {exact: true}).waitFor();
      await confirmation.click();
      assert(await view(page, "transaction").isHidden());
      await view(page, "amount").fill("500");
      await page.getByText("CHF 500 invested · 2.5% of the loan").waitFor();
      await confirmation.click();
      const interactionMs = Date.now() - start;
      assert(interactionMs < 8000, "Interactive flow took too long");
      console.log(`Search to confirmation click · ${interactionMs} ms`);
      await page.getByText("✓ Confirmed on-chain").waitFor({timeout: 90000});
      assert.equal(await page.locator("#checks .passed").count(), 8);
      assert.match(await view(page, "transaction-hash").innerText(), /^0x[a-f0-9]{64}$/);
      await view(page, "settlement").waitFor();
      assert.equal(await view(page, "tokens").innerText(), "CHF 500");
      assert.equal(await view(page, "balance").innerText(), "CHF 0");
      if (onSepolia) assert.match(await view(page, "receipt").getAttribute("href"), /^https:\/\/sepolia.arbiscan.io\/tx\/0x/);
      if (process.env.AUDIENCE_TEST_SCREENSHOT && page === phones[0]) {
        await page.screenshot({path: process.env.AUDIENCE_TEST_SCREENSHOT + "-settled.png", fullPage: true});
      }
    };
    await buy(phones[0]);
    assert.equal(await view(phones[1], "balance").innerText(), "CHF 500");
    const celebrationTimes = Promise.allSettled([...phones, presenter].map(async page => {
      await view(page, "celebration").waitFor({timeout: 90000});
      assert.equal(await view(page, "percent").innerText(), "100%");
      assert.equal(await page.locator("#chain .block").count(), 3);
      await page.getByRole("dialog", {name: "Sarah can start university!"}).waitFor();
      assert.equal(await page.locator(".future-art img").count(), 2);
      return Date.now();
    }));
    await buy(phones[1], true);
    const observed = await celebrationTimes;
    const times = observed.map(result => {
      if (result.status === "rejected") throw result.reason;
      return result.value;
    });
    const spread = Math.max(...times) - Math.min(...times);
    assert(spread < 2000, "Celebration spread " + spread + "ms");
    if (process.env.AUDIENCE_TEST_SCREENSHOT) {
      await presenter.screenshot({path: process.env.AUDIENCE_TEST_SCREENSHOT + "-celebration.png", fullPage: true});
    }
    assert.deepEqual(errors, []);
    console.log(`${mode} / ${phone}: two independent phone wallets, reload, purchase animations, verified hashes, shared blocks, and 100% celebration passed (${spread} ms spread).`);
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });

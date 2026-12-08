/* Run against disposable Anvil or an approved Sepolia rehearsal. Requires Playwright. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const playwright = require("playwright");

const audience = process.env.AUDIENCE_TEST_URL || "http://localhost:8000/projects/AgentConnect/demo/";
const admin = fs.readFileSync(process.env.AUDIENCE_TEST_PRESENTER_FILE, "utf8").trim();
const onSepolia = new URL(audience).protocol === "https:";
const mode = process.env.AUDIENCE_TEST_BROWSER || "chromium";
const engine = playwright[mode];
const phone = mode === "webkit" ? "iPhone 13" : "Pixel 7";

async function main() {
  const browser = await engine.launch();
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
    await presenter.getByRole("button", {name: "Unlock presenter view"}).click();
    await view(presenter, "controls").waitFor();
    await view(presenter, "seed-funding").fill("19800");
    await view(presenter, "open-session").click();
    await view(presenter, "audience-link").waitFor({timeout: 90000});
    const url = await view(presenter, "audience-link").getAttribute("href");
    assert(url.startsWith(audience + "#join="));

    const contexts = await Promise.all([0, 1].map(() => browser.newContext(playwright.devices[phone])));
    const phones = await Promise.all(contexts.map(async context => {
      const page = await context.newPage();
      watch(page);
      await page.goto(url);
      await page.getByText("100 CHF-D", {exact: true}).waitFor({timeout: 90000});
      assert(!(await page.locator("body").innerText()).match(/Alpine Ore|Birch|Summit|Marketplace/i));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth));
      return page;
    }));
    const wallets = await Promise.all(phones.map(page => view(page, "wallet-address").innerText()));
    assert.notEqual(wallets[0], wallets[1]);
    await phones[0].reload();
    await phones[0].getByText("100 CHF-D", {exact: true}).waitFor();
    assert.equal(await view(phones[0], "wallet-address").innerText(), wallets[0]);

    const buy = async page => {
      await page.getByRole("button", {name: "Find my match"}).click();
      await page.getByText("Recommended · Sarah’s education loan").waitFor();
      const confirmation = page.getByRole("button", {name: "Confirm investment"});
      await confirmation.waitFor();
      assert.equal(await page.locator("#checks .passed").count(), 3);
      await confirmation.click();
      await page.getByText("✓ Confirmed on-chain").waitFor({timeout: 90000});
      assert.match(await view(page, "transaction-hash").innerText(), /^0x[a-f0-9]{64}$/);
      await view(page, "settlement").waitFor();
      assert.equal(await view(page, "tokens").innerText(), "100");
      assert.equal(await view(page, "balance").innerText(), "0 CHF-D");
      if (onSepolia) assert.match(await view(page, "receipt").getAttribute("href"), /^https:\/\/sepolia.arbiscan.io\/tx\/0x/);
      if (process.env.AUDIENCE_TEST_SCREENSHOT && page === phones[0]) {
        await page.screenshot({path: process.env.AUDIENCE_TEST_SCREENSHOT + "-settled.png", fullPage: true});
      }
    };
    await buy(phones[0]);
    assert.equal(await view(phones[1], "balance").innerText(), "100 CHF-D");
    await view(phones[1], "investors").getByText("1 investor", {exact: true}).waitFor();
    const celebrationTimes = Promise.all([...phones, presenter].map(async page => {
      await view(page, "celebration").waitFor({timeout: 90000});
      assert.equal(await view(page, "percent").innerText(), "100%");
      assert.equal(await page.locator("#chain .block").count(), 3);
      await page.getByText("Together, you funded Sarah's future.").waitFor();
      assert.equal(await page.locator(".future-art img").count(), 2);
      return Date.now();
    }));
    await buy(phones[1]);
    const times = await celebrationTimes;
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

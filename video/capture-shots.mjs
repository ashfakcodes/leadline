import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const shotsDir = path.join(__dirname, "screenshots");
fs.mkdirSync(shotsDir, { recursive: true });

function findPuppeteerCore() {
  const npxRoot = path.join(os.homedir(), "AppData", "Local", "npm-cache", "_npx");
  for (const dir of fs.readdirSync(npxRoot)) {
    const pkgDir = path.join(npxRoot, dir, "node_modules", "puppeteer-core");
    if (fs.existsSync(path.join(pkgDir, "package.json"))) {
      return pkgDir;
    }
  }
  throw new Error("Could not locate puppeteer-core in npm _npx cache.");
}

function findChromeBinary() {
  const chromeBase = path.join(os.homedir(), ".cache", "hyperframes", "chrome", "chrome-headless-shell");
  for (const ver of fs.readdirSync(chromeBase)) {
    const exe = path.join(chromeBase, ver, "chrome-headless-shell-win64", "chrome-headless-shell.exe");
    if (fs.existsSync(exe)) {
      return exe;
    }
  }
  throw new Error("Could not locate chrome-headless-shell.exe under ~/.cache/hyperframes/chrome.");
}

const require = createRequire(import.meta.url);
const puppeteer = require(findPuppeteerCore());
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const url = process.env.LEADLINE_URL || "http://127.0.0.1:8000/";
const browser = await puppeteer.launch({
  executablePath: findChromeBinary(),
  headless: true,
  args: ["--no-sandbox", "--disable-dev-shm-usage", "--font-render-hinting=none"],
});

try {
  const page = await browser.newPage();
  // 1440x810 at 2x deviceScaleFactor -> crisp 2880x1620 (exact 16:9 Retina PNGs)
  await page.setViewport({ width: 1440, height: 810, deviceScaleFactor: 2 });
  await page.goto(url, { waitUntil: "networkidle2", timeout: 30000 });
  await page.waitForSelector("#radar-symbol option", { timeout: 15000 });
  await sleep(600);

  // Beat 1: Hero + $50k Order Size
  await page.click("#radar-size-btn");
  await page.waitForSelector("#radar-size-options .preset-option", { visible: true });
  await page.evaluate(() => {
    const opts = [...document.querySelectorAll("#radar-size-options .preset-option")];
    const target = opts.find((b) => b.textContent.includes("$50,000"));
    if (target) target.click();
  });
  await sleep(250);
  await page.evaluate(() => window.scrollTo(0, 0));
  await sleep(200);
  await page.screenshot({ path: path.join(shotsDir, "01-hero-50k.png") });
  console.log("Captured 01-hero-50k.png");

  // Beat 2: Radar Scan Venues
  await page.click("#radar-submit-btn");
  await page.waitForFunction(
    () => {
      const res = document.getElementById("radar-results");
      const rows = document.querySelectorAll("#venues-tbody tr");
      return res && !res.hidden && rows.length > 0;
    },
    { timeout: 30000 }
  );
  await sleep(450);
  await page.evaluate(() => {
    const panel = document.getElementById("panel-radar");
    if (panel) panel.scrollIntoView({ block: "start" });
  });
  await sleep(250);
  await page.screenshot({ path: path.join(shotsDir, "02-radar-venues.png") });
  console.log("Captured 02-radar-venues.png");

  // Beat 3: Snapshot -> Backtester + Equity Curve @ OOS 40%
  await page.click("#btn-snapshot-to-backtest");
  await page.waitForFunction(
    () => {
      const res = document.getElementById("bt-results");
      const paths = document.querySelectorAll("#equity-chart path");
      return res && !res.hidden && paths.length >= 2;
    },
    { timeout: 60000 }
  );
  // Wait for 2400ms staggered SVG curve animation + scrollIntoView to finish cleanly
  await sleep(3400);
  await page.evaluate(() => {
    const block = document.querySelector(".chart-block");
    if (block) block.scrollIntoView({ block: "center" });
  });
  await sleep(250);

  const chartRect = await page.evaluate(() => {
    const r = document.getElementById("equity-chart").getBoundingClientRect();
    return { left: r.left, top: r.top, width: r.width, height: r.height };
  });
  // Place crosshair near the 60/40 OOS split marker
  await page.mouse.move(chartRect.left + chartRect.width * 0.625, chartRect.top + chartRect.height * 0.5);
  await sleep(250);
  await page.screenshot({ path: path.join(shotsDir, "03-equity-chart-oos.png") });
  console.log("Captured 03-equity-chart-oos.png");

  // Beat 4: Execution Drag + Metrics Table
  await page.evaluate(() => {
    const strip = document.getElementById("bt-drag-strip");
    if (strip) {
      const top = strip.getBoundingClientRect().top + window.scrollY - 24;
      window.scrollTo(0, top);
    }
  });
  await sleep(250);
  await page.screenshot({ path: path.join(shotsDir, "04-execution-drag-metrics.png") });
  console.log("Captured 04-execution-drag-metrics.png");

  // Beat 5: AI Regime Analysis & Counterfactual Spec
  await page.evaluate(() => {
    const ai = document.querySelector(".ai-panel");
    if (ai) {
      const top = ai.getBoundingClientRect().top + window.scrollY - 24;
      window.scrollTo(0, top);
    }
  });
  await sleep(250);
  await page.screenshot({ path: path.join(shotsDir, "05-ai-regime-oos.png") });
  console.log("Captured 05-ai-regime-oos.png");

  // Beat 6: Custom Trade Journal CSV Mode
  await page.evaluate(() => {
    const form = document.getElementById("backtest-form");
    if (form) form.scrollIntoView({ block: "start" });
  });
  await page.select("#bt-strategy", "custom_csv");
  await page.evaluate(() => {
    const grp = document.getElementById("csv-upload-group");
    if (grp) grp.open = true;
  });
  await page.click("#btn-load-sample-csv");
  await sleep(250);
  await page.evaluate(() => {
    const tablist = document.querySelector(".tablist-row");
    if (tablist) tablist.scrollIntoView({ block: "start" });
  });
  await sleep(200);
  await page.screenshot({ path: path.join(shotsDir, "06-csv-journal.png") });
  console.log("Captured 06-csv-journal.png");
} finally {
  await browser.close();
}

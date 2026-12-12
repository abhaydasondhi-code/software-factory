// Clicks through a web app like a person, in a real browser, from a JSON spec. Writes result.json and screenshots.
//
//   node driver.mjs spec.json out_dir
//
// spec: {"base_url": "http://localhost:5173", "crawl": true, "max_pages": 8,
//        "flows": [{"name": "Add a task", "criteria": ["AC1"], "steps": [
//            {"goto": "/"}, {"fill": {"label": "Title", "value": "Buy milk"}}, {"click": "Add"},
//            {"expect_text": "Buy milk"}, {"screenshot": "task added"}]}]}
//
// Steps: goto, click, fill, select, check, press, expect_text, expect_no_text, expect_url, expect_visible, wait, screenshot.
// A target is a string (visible text, a button or link name, or a label) or {text|label|placeholder|role+name|testid|selector}.
import fs from "node:fs";
import path from "node:path";
import { chromium } from "playwright-core";

const [, , specPath, outDir] = process.argv;
const spec = JSON.parse(fs.readFileSync(specPath, "utf8"));
const base = spec.base_url.replace(/\/$/, "");
const STEP_MS = spec.step_timeout_ms || 8000;
fs.mkdirSync(outDir, { recursive: true });

const slug = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40) || "page";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function launch() {
  let last;
  for (const opts of [{ channel: "chrome" }, {}]) {   // the installed Chrome first, then Playwright's own Chromium
    try {
      return await chromium.launch({ headless: true, ...opts });
    } catch (e) {
      last = e;
    }
  }
  throw last;
}

function watch(page, sink) {
  // "Failed to load resource" repeats what the response hook already reports (and flags a missing favicon): skip it
  page.on("console", (m) => { if (m.type() === "error" && !/^Failed to load resource/.test(m.text())) sink.push("console: " + m.text().slice(0, 300)); });
  page.on("pageerror", (e) => sink.push("page error: " + String(e.message || e).slice(0, 300)));
  page.on("response", (r) => {
    if (r.status() >= 500 && r.url().startsWith(base)) sink.push(`HTTP ${r.status()} ${r.request().method()} ${r.url().slice(base.length) || "/"}`);
  });
  page.on("requestfailed", (r) => {
    if (r.url().startsWith(base)) sink.push(`request failed: ${r.method()} ${r.url().slice(base.length)} (${r.failure()?.errorText})`);
  });
}

// Candidate locators for a target, most specific first.
function candidates(page, t, kind) {
  if (typeof t === "string") t = { text: t };
  const c = [];
  if (t.selector) c.push(page.locator(t.selector));
  if (t.testid) c.push(page.getByTestId(t.testid));
  if (t.role) c.push(page.getByRole(t.role, t.name ? { name: t.name } : {}));
  if (t.label) c.push(page.getByLabel(t.label));
  if (t.placeholder) c.push(page.getByPlaceholder(t.placeholder));
  const text = t.text || t.name;
  if (text) {
    if (kind === "click") {
      c.push(page.getByRole("button", { name: text }), page.getByRole("link", { name: text }),
             page.getByRole("tab", { name: text }), page.getByRole("menuitem", { name: text }));
    }
    if (kind === "field") {
      c.push(page.getByLabel(text), page.getByPlaceholder(text), page.getByRole("textbox", { name: text }),
             page.getByRole("combobox", { name: text }), page.locator(`[name="${text.replace(/"/g, "")}"]`));
    }
    c.push(page.getByText(text, { exact: true }), page.getByText(text));
  }
  return c;
}

async function find(page, t, kind, timeout = STEP_MS) {
  const end = Date.now() + timeout;
  while (true) {
    for (const loc of candidates(page, t, kind)) {
      try {
        const n = await loc.count();
        for (let i = 0; i < Math.min(n, 5); i++) {
          if (await loc.nth(i).isVisible()) return loc.nth(i);
        }
      } catch { /* a bad selector: try the next candidate */ }
    }
    if (Date.now() > end) throw new Error(`could not find ${JSON.stringify(t)} on ${page.url()}`);
    await sleep(250);
  }
}

async function visibleText(page) {
  try { return (await page.locator("body").innerText()).replace(/\n{3,}/g, "\n\n").slice(0, 1500); } catch { return ""; }
}

async function shot(page, name, list) {
  const file = `${String(list.length + 1).padStart(2, "0")}-${slug(name)}.png`;
  try {
    await page.screenshot({ path: path.join(outDir, file), fullPage: true });
    list.push(file);
  } catch { /* a screenshot never fails the check */ }
  return file;
}

async function step(page, s, shots) {
  const [op] = Object.keys(s);
  const v = s[op];
  switch (op) {
    case "goto": await page.goto(new URL(v || "/", base + "/").href, { waitUntil: "domcontentloaded" }); await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {}); return;
    case "click": await (await find(page, v, "click")).click({ timeout: STEP_MS }); await page.waitForLoadState("networkidle", { timeout: 4000 }).catch(() => {}); return;
    case "fill": await (await find(page, v, "field")).fill(String(v.value ?? ""), { timeout: STEP_MS }); return;
    case "select": {
      const el = await find(page, v, "field");
      try { await el.selectOption({ label: String(v.value) }, { timeout: STEP_MS }); }
      catch { await el.selectOption(String(v.value), { timeout: STEP_MS }); }
      return;
    }
    case "check": await (await find(page, v, "field")).check({ timeout: STEP_MS }); return;
    case "press": await page.keyboard.press(String(v)); await page.waitForLoadState("networkidle", { timeout: 4000 }).catch(() => {}); return;
    case "expect_text": await find(page, { text: String(v) }, "text"); return;
    case "expect_visible": await find(page, v, "any"); return;
    case "expect_no_text": {
      await sleep(500);
      const n = await page.getByText(String(v)).count();
      if (n) throw new Error(`text should not be on the page but is: ${JSON.stringify(v)}`);
      return;
    }
    case "expect_url": {
      const end = Date.now() + STEP_MS;
      while (!page.url().includes(String(v))) {
        if (Date.now() > end) throw new Error(`expected the URL to contain ${JSON.stringify(v)}, it is ${page.url()}`);
        await sleep(200);
      }
      return;
    }
    case "wait": await sleep(Math.min(Number(v) || 500, 10000)); return;
    case "screenshot": await shot(page, v, shots); return;
    default: throw new Error(`unknown step ${JSON.stringify(s)}`);
  }
}

// What a page offers, so the tester can write flows with names that exist.
async function inventory(page) {
  return await page.evaluate(() => {
    const vis = (e) => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
    const txt = (e) => (e.innerText || e.value || e.getAttribute("aria-label") || "").trim().replace(/\s+/g, " ").slice(0, 60);
    const label = (e) => {
      if (e.labels && e.labels[0]) return txt(e.labels[0]);
      return e.getAttribute("aria-label") || e.getAttribute("placeholder") || e.getAttribute("name") || "";
    };
    return {
      title: document.title,
      headings: [...document.querySelectorAll("h1,h2,h3")].filter(vis).map(txt).filter(Boolean).slice(0, 12),
      buttons: [...document.querySelectorAll("button,[role=button],input[type=submit]")].filter(vis).map(txt).filter(Boolean).slice(0, 20),
      links: [...document.querySelectorAll("a[href]")].filter(vis).map((a) => ({ text: txt(a), href: a.getAttribute("href") })).slice(0, 25),
      fields: [...document.querySelectorAll("input:not([type=hidden]),textarea,select")].filter(vis)
        .map((e) => ({ label: label(e), type: e.type || e.tagName.toLowerCase() })).slice(0, 20),
    };
  });
}

const result = { base_url: base, pages: [], flows: [], errors: [] };
let browser;
try {
  browser = await launch();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });

  if (spec.crawl) {
    const page = await ctx.newPage();
    const errs = [];
    watch(page, errs);
    const todo = ["/"], seen = new Set();
    const shots = [];
    while (todo.length && seen.size < (spec.max_pages || 8)) {
      const p = todo.shift();
      if (seen.has(p)) continue;
      seen.add(p);
      const before = errs.length;
      try {
        const resp = await page.goto(base + p, { waitUntil: "domcontentloaded", timeout: 20000 });
        await page.waitForLoadState("networkidle", { timeout: 5000 }).catch(() => {});
        const inv = await inventory(page);
        const file = await shot(page, "page " + p, shots);
        result.pages.push({ path: p, status: resp ? resp.status() : null, screenshot: file, errors: errs.slice(before), ...inv,
                            text: (await visibleText(page)).slice(0, 600) });
        for (const l of inv.links) {
          try {
            const u = new URL(l.href, page.url());
            if (u.origin === new URL(base).origin && !/log-?out|sign-?out/i.test(u.pathname + l.text)) todo.push(u.pathname + u.search);
          } catch { /* mailto: and the like */ }
        }
      } catch (e) {
        result.pages.push({ path: p, error: String(e.message || e).slice(0, 300), errors: errs.slice(before) });
      }
    }
    await page.close();
  }

  for (const [i, flow] of (spec.flows || []).entries()) {
    const fctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });   // a fresh visitor for every flow
    const page = await fctx.newPage();
    const errs = [], shots = [];
    watch(page, errs);
    const r = { name: flow.name, criteria: flow.criteria || [], ok: true, steps: (flow.steps || []).length, screenshots: shots };
    const prefix = `flow${i + 1}`;
    const local = (name) => `${prefix} ${name}`;
    try {
      if (!(flow.steps || []).length || !("goto" in flow.steps[0])) await step(page, { goto: "/" }, shots);
      for (const [n, s] of (flow.steps || []).entries()) {
        try {
          await step(page, "screenshot" in s ? { screenshot: local(s.screenshot) } : s, shots);
        } catch (e) {
          r.ok = false;
          r.failed_step = n + 1;
          r.step = s;
          r.error = String(e.message || e).split("\n")[0].slice(0, 300);
          break;
        }
      }
    } catch (e) {
      r.ok = false;
      r.error = String(e.message || e).slice(0, 300);
    }
    await shot(page, local(r.ok ? "end" : "failed here"), shots);
    if (!r.ok) r.page_text = await visibleText(page);
    r.url = page.url();
    r.errors = errs.slice(0, 10);
    result.flows.push(r);
    await fctx.close();
  }
} catch (e) {
  result.fatal = String(e.message || e).slice(0, 500);
} finally {
  if (browser) await browser.close().catch(() => {});
  fs.writeFileSync(path.join(outDir, "result.json"), JSON.stringify(result, null, 2));
}

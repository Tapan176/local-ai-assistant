// End-to-end: a real browser against the real app on real Postgres, with a fake AI model (tests/e2e/fake_llm.py).
// 1) python tests/e2e/run_server.py      2) node tests/e2e/e2e.js
// Needs playwright-core and an installed Chromium-based browser: PLAYWRIGHT=<module path> BROWSER=<exe path> if not found by default.
const fs = require("fs");
const { chromium } = require(process.env.PLAYWRIGHT || "playwright-core");
const BROWSER = process.env.BROWSER || "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe";
const APP = `http://127.0.0.1:${process.env.E2E_PORT || 8793}`;
const LLM = `http://127.0.0.1:${process.env.E2E_LLM_PORT || 8899}`;
const TOKEN = ["e2e", "access", "token"].join("-");     // the local test server's throwaway value
const SHOTS = process.env.E2E_SHOTS || "";

process.on("unhandledRejection", (e) => { if (e && e.name === "TargetClosedError") return; console.error(e); process.exit(1); });
process.on("uncaughtException", (e) => { if (e && e.name === "TargetClosedError") return; console.error(e); process.exit(1); });
let failures = 0, passes = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "   " + String(extra).slice(0, 300))); if (cond) passes++; else failures++; };
const api = async (path, method = "GET", body) => {
    const r = await fetch(APP + path, { method, headers: { Authorization: `Bearer ${TOKEN}`, "Content-Type": "application/json" }, body: body === undefined ? undefined : JSON.stringify(body) });
    return { status: r.status, body: await r.json().catch(() => ({})) };
};
const llmLog = async () => (await (await fetch(LLM)).json()).requests;
const llmMode = (mode) => fetch(LLM + "/control", { method: "POST", body: JSON.stringify({ mode }) });
const day = (n) => new Date(Date.now() + n * 86400e3).toISOString().slice(0, 10);

// a small real PNG made on the spot (a solid square)
function png() {
    const zlib = require("zlib");
    const w = 40, h = 40, raw = Buffer.alloc((w * 3 + 1) * h, 180);
    for (let y = 0; y < h; y++) raw[y * (w * 3 + 1)] = 0;
    const crcTable = Array.from({ length: 256 }, (_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
    const crc = (b) => { let c = 0xffffffff; for (const x of b) c = crcTable[(c ^ x) & 255] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
    const chunk = (type, data) => { const len = Buffer.alloc(4); len.writeUInt32BE(data.length); const body = Buffer.concat([Buffer.from(type), data]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(body)); return Buffer.concat([len, body, c]); };
    const ihdr = Buffer.alloc(13); ihdr.writeUInt32BE(w, 0); ihdr.writeUInt32BE(h, 4); ihdr[8] = 8; ihdr[9] = 2;
    return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk("IHDR", ihdr), chunk("IDAT", zlib.deflateSync(raw)), chunk("IEND", Buffer.alloc(0))]);
}

const FAKE_SPEECH = () => {
    window.__recs = [];
    const Fake = class { constructor() { this.started = 0; window.__recs.push(this); } start() { this.started += 1; } stop() { if (this.onend) this.onend(); } abort() {} };
    window.SpeechRecognition = Fake; window.webkitSpeechRecognition = Fake;
};

async function session(browser, options, label) {
    const ctx = await browser.newContext({ acceptDownloads: true, ...options });
    const page = await ctx.newPage();
    const errors = [];
    page.on("pageerror", (e) => errors.push(String(e)));
    page.on("console", (m) => { if (m.type() === "error" && !/Failed to load resource|401|cdn\.|cdnjs|jsdelivr/.test(m.text())) errors.push(m.text()); });
    await page.addInitScript(FAKE_SPEECH);
    page.errors = errors; page.label = label;
    return { ctx, page };
}
async function unlock(page) {
    await page.goto(APP + "/web/index.html", { waitUntil: "networkidle" });
    await page.waitForSelector("#auth-overlay:not(.hidden)", { timeout: 15000 });
    await page.fill("#auth-input", TOKEN);
    await page.click("#auth-submit");
    await page.waitForFunction(() => /online/i.test(document.getElementById("conn-pill").textContent), null, { timeout: 20000 });
}
const lastAssistant = (page) => page.evaluate(() => { const rows = [...document.querySelectorAll("#chat-history .message.assistant:not(.working)")]; return rows.length ? rows[rows.length - 1].textContent : ""; });
async function ask(page, text, expect, timeout = 20000) {
    const before = await page.locator("#chat-history .message.assistant:not(.working)").count();
    await page.fill("#user-input", text);
    await page.click("#send-btn");
    await page.waitForFunction((n) => document.querySelectorAll("#chat-history .message.assistant:not(.working)").length > n && !document.querySelector("#chat-history .message.working"), before, { timeout });
    if (expect) await page.waitForFunction((src) => { const rows = [...document.querySelectorAll("#chat-history .message.assistant:not(.working)")]; return new RegExp(src, "i").test(rows[rows.length - 1].textContent); }, expect.source, { timeout }).catch(() => {});
    return lastAssistant(page);
}
const nav = async (page, dest) => {
    const wide = (await page.viewportSize()).width > 1000;
    if (!wide && ["skills", "history", "settings"].includes(dest)) { await page.click('.bnav-btn[data-dest="more"]'); await page.click(`#more-${dest}`); }
    else await page.click(`.bnav-btn[data-dest="${dest}"]`);
    await page.waitForTimeout(500);
};
const chat = async (page) => { const wide = (await page.viewportSize()).width > 1000; if (!wide) await page.click('.bnav-btn[data-dest="chat"]'); await page.waitForTimeout(300); };
const text = (page, sel) => page.locator(sel).innerText();
const noSideways = async (page, where) => check(`${page.label}: ${where} does not scroll sideways`, !(await page.evaluate(() => document.documentElement.scrollWidth > window.innerWidth + 1)));
const shot = async (page, name) => { if (SHOTS) await page.screenshot({ path: `${SHOTS}/e2e-${page.label}-${name}.png` }); };
async function openSetting(page, id) {
    await nav(page, "settings");
    await page.waitForSelector(`#panel-settings details[data-id="${id}"] > summary`);
    if (!(await page.$eval(`#panel-settings details[data-id="${id}"]`, (d) => d.open))) await page.click(`#panel-settings details[data-id="${id}"] > summary`);
    await page.waitForTimeout(700);
    return `#panel-settings details[data-id="${id}"]`;
}

(async () => {
    const health = await api("/health").catch(() => null);
    check("server: healthy, on Postgres, token required", health && health.body.status === "ok" && health.body.database === "postgres" && health.body.auth_required === true, JSON.stringify(health && health.body));
    check("server: the API refuses a request without the token", (await fetch(APP + "/api/expenses")).status === 401);
    await api("/api/expenses/payments", "POST", { title: "Money borrowed from a friend", kind: "open", total: 50000, grp: "Personal", category: "personal" });
    await api("/api/expenses/payments", "POST", { title: "Demo card bill", kind: "due", emi_amount: 1500, total: 1500, first_due: day(2), category: "card" });
    const browser = await chromium.launch({ executablePath: BROWSER, headless: true });

    // ═════ desktop ═════
    const d = await session(browser, { viewport: { width: 1366, height: 768 }, colorScheme: "dark" }, "desktop");
    let page = d.page;
    await page.goto(APP + "/web/index.html", { waitUntil: "networkidle" });
    await page.waitForSelector("#auth-overlay:not(.hidden)", { timeout: 15000 });
    await page.fill("#auth-input", "wrong-token"); await page.click("#auth-submit"); await page.waitForTimeout(1500);
    check("auth: a wrong token is refused and the screen stays locked", /not accepted/i.test(await text(page, "#auth-msg")));
    await unlock(page);
    check("auth: the right token unlocks and connects", await page.locator("#auth-overlay.hidden").count() === 1);
    check("home: the core is animating", await page.evaluate(() => window.TapanOrb.running()));
    const boxes = await page.evaluate(() => ({ home: document.getElementById("empty-state").getBoundingClientRect().bottom, composer: document.getElementById("composer").getBoundingClientRect().top }));
    check("home: the suggestions end above the message box (no overlap)", boxes.home <= boxes.composer + 1, JSON.stringify(boxes));
    check("home: tapping app words cannot select them, so no search pop-up", await page.evaluate(() => getComputedStyle(document.querySelector(".starter b")).userSelect === "none" && getComputedStyle(document.getElementById("user-input")).userSelect === "text"));
    await shot(page, "home"); await noSideways(page, "home");

    // chat through the agent and the model
    check("chat: a message goes to the model and the answer appears", /Hello from the test model/.test(await ask(page, "hello", /test model/)));
    check("chat: your message and the reply bubbles are selectable but tap-safe", await page.evaluate(() => { const b = document.querySelector("#chat-history .bubble"); return b.getAttribute("tabindex") === "-1" && getComputedStyle(b).userSelect === "text"; }));
    const owe = await ask(page, "What is due i owe to someone", /owe/);
    check("grounding: 'what do I owe' is answered from the real data the app looked up", /50,000/.test(owe) && /no due date/.test(owe), owe);
    let log = await llmLog();
    const oweReq = log.filter((r) => /owe/.test(r.user)).pop();
    check("grounding: the model received live data, the capability map and the tools", oweReq && oweReq.live && oweReq.capabilities && oweReq.tools.includes("expense_summary") && oweReq.max_tokens === 2048, JSON.stringify(oweReq && { ...oweReq, tools: oweReq.tools.length }));
    check("grounding: the chat shows what was checked", /payment|expense/i.test(await lastAssistant(page)) || await page.locator(".tool-chip.done").count() > 0);

    await ask(page, "remind me to call mom tomorrow at 5pm", /Done/);
    const rem = await api("/api/briefing");
    check("tools: a reminder set in chat is really saved", JSON.stringify(rem.body).includes("call mom"));
    await nav(page, "today");
    await page.waitForFunction(() => /call mom/i.test(document.getElementById("panel-today").textContent), null, { timeout: 10000 }).catch(() => {});
    check("today: the new reminder is on the Today screen", /call mom/i.test(await text(page, "#panel-today")));

    // money
    await nav(page, "money");
    await page.waitForFunction(() => /50,000|Demo card/i.test(document.getElementById("panel-money").textContent), null, { timeout: 10000 }).catch(() => {});
    check("money: the overview shows the payments", /50,000/.test(await text(page, "#panel-money")));
    await shot(page, "money"); await noSideways(page, "money");

    // work
    await nav(page, "work");
    await page.getByRole("button", { name: "+ Task with details" }).click();
    await page.locator('#panel-work form[aria-label="Add a task with details"] input[name="title"]').fill("Send the demo report");
    await page.locator('#panel-work form button[type="submit"]', { hasText: "Add task" }).click();
    await page.waitForFunction(() => /Send the demo report/.test(document.getElementById("panel-work").textContent), null, { timeout: 10000 }).catch(() => {});
    const work = await api("/api/work");
    check("work: a task added on screen is saved", work.body.tasks.some((t) => t.title === "Send the demo report"), JSON.stringify(work.body.tasks.map((t) => t.title)) + " | " + (await text(page, "#toast")));

    // growth
    await nav(page, "growth");
    await page.getByRole("button", { name: "+ Add to journal" }).click();
    await page.locator('#panel-growth form textarea[name="body"]').fill("Test the whole path, not only the parts");
    await page.locator('#panel-growth form button[type="submit"]').click();
    await page.waitForTimeout(1500);
    check("growth: a journal entry is saved", (await api("/api/notebook?space=growth")).body.notes.some((n) => /whole path/.test(n.body)));

    // skills and learning
    await nav(page, "skills");
    await page.getByRole("button", { name: "+ Add a skill" }).click();
    await page.locator('#panel-skills form input[name="name"]').fill("Demo SQL");
    await page.getByRole("button", { name: "Add skill", exact: true }).click();
    await page.waitForFunction(() => /Demo SQL/.test(document.getElementById("panel-skills").textContent), null, { timeout: 10000 }).catch(() => {});
    check("skills: a skill added on screen is saved", (await api("/api/learning")).body.skills.some((s) => s.name === "Demo SQL"));
    await page.getByRole("button", { name: "Learning", exact: true }).click();
    await page.getByRole("button", { name: "Demo SQL", exact: true }).click();
    await page.getByRole("button", { name: /Make a learning plan for Demo SQL/ }).click();
    await page.waitForSelector("#panel-skills .sk-step", { timeout: 15000 });
    check("learning: the AI writes the plan", /Learn the basics/.test(await text(page, "#panel-skills")) && await page.locator("#panel-skills .sk-step").count() === 3);
    await page.locator("#panel-skills .sk-step input").first().check();
    await page.waitForTimeout(1500);
    await page.getByRole("button", { name: /^Log practice for Demo SQL$/ }).last().click();
    await page.locator('#panel-skills form input[name="minutes"]').fill("30");
    await page.getByRole("button", { name: "Log it" }).click();
    await page.waitForTimeout(1500);
    const sk = (await api("/api/learning")).body.skills.find((s) => s.name === "Demo SQL");
    check("learning: the ticked step and the practice time are saved", sk && sk.steps_done === 1 && sk.minutes_week === 30, JSON.stringify(sk && [sk.steps_done, sk.minutes_week]));
    await shot(page, "skills"); await noSideways(page, "skills");
    await page.getByRole("button", { name: /^Teach me: Do three exercises$/ }).click();
    await page.waitForFunction(() => /Here is the lesson/.test(document.getElementById("chat-history").textContent), null, { timeout: 15000 }).catch(() => {});
    check("learning: 'Teach me' asks in chat and the lesson arrives", /Here is the lesson/.test(await text(page, "#chat-history")));

    // settings: briefing, routines, memory graph, export
    let box = await openSetting(page, "daily-digest");
    await page.locator(`${box} #digest-on`).check(); await page.locator(`${box} #digest-time`).fill("07:15");
    await page.locator(`${box} form button[type="submit"]`).click(); await page.waitForTimeout(1200);
    const dg = (await api("/api/digest")).body;
    check("settings: the daily briefing is saved", dg.enabled === true && dg.time === "07:15");
    await page.getByRole("button", { name: "Send it to me now" }).click();
    await page.waitForFunction(() => /Good morning ·/.test(document.getElementById("chat-history").textContent), null, { timeout: 25000 }).catch(() => {});
    check("briefing: 'send now' arrives in the chat", /Good morning ·/.test(await text(page, "#chat-history")));
    box = await openSetting(page, "routines");
    await page.locator(`${box} input[name="routine-title"]`).fill("Demo scan");
    await page.locator(`${box} textarea`).fill("What payments are due this week?");
    await page.locator(`${box} form button[type="submit"]`).click();
    await page.waitForSelector(`${box} article`, { timeout: 10000 });
    await page.getByRole("button", { name: "Run Demo scan now" }).click();
    await page.waitForFunction(() => /Routine report: nothing urgent/.test(document.getElementById("chat-history").textContent), null, { timeout: 30000 }).catch(() => {});
    check("routines: 'Run now' runs it and the report arrives in the chat", /Routine report: nothing urgent/.test(await text(page, "#chat-history")));
    log = await llmLog();
    const rr = log.filter((r) => /saved routine/.test(r.user)).pop();
    check("routines: only reading tools were offered to the model", rr && rr.tools.includes("expense_summary") && !rr.tools.some((t) => ["add_task", "set_reminder", "forget", "mark_emi_paid", "delete_task", "log_expense"].includes(t)), JSON.stringify(rr && rr.tools));
    box = await openSetting(page, "connections");
    await page.locator(`${box} input[name="calendar-url"]`).fill("https://127.0.0.1/private.ics");
    await page.locator(`${box} form[aria-label="Add a calendar"] button[type="submit"]`).click(); await page.waitForTimeout(1500);
    check("connections: an address on the server's own network is refused with a reason", /private\/local/.test(await text(page, box)));
    await api("/api/graph/links", "POST", { a: "Zorya", relation: "works at", b: "Quillon Labs" });
    box = await openSetting(page, "memory-graph");
    check("memory graph: connections are listed", /Zorya → works at → Quillon Labs/.test(await text(page, box)));
    box = await openSetting(page, "your-data");
    const [download] = await Promise.all([page.waitForEvent("download", { timeout: 20000 }), page.getByRole("button", { name: "Download my data" }).click()]);
    const exported = fs.readFileSync(await download.path(), "utf8");
    check("export: the download holds the data and never the access token or key", /Money borrowed from a friend/.test(exported) && /Demo SQL/.test(exported) && !exported.includes(TOKEN) && !exported.includes(["e2e", "not", "a", "real", "key"].join("-")));
    box = await openSetting(page, "status");
    check("status: shows the AI model answering", /openrouter/i.test(await text(page, box)));
    await shot(page, "settings"); await noSideways(page, "settings");

    // picture
    await page.setInputFiles("#file-input", { name: "receipt.png", mimeType: "image/png", buffer: png() });
    await page.waitForSelector("#attach-tray li img", { timeout: 10000 });
    const pic = await ask(page, "what is this receipt", /receipt/);
    check("pictures: an attached picture is read and answered", /Demo Cafe/.test(pic) && await page.locator("#chat-history .message.user .msg-images img").count() >= 1, pic);

    // wake word through the real page logic
    await page.click("#wake-btn"); await page.waitForTimeout(500);
    const before = await page.locator("#chat-history .message.user").count();
    await page.evaluate(() => { const r = window.__recs.filter((x) => x.continuous).pop(); r.onresult({ resultIndex: 0, results: [Object.assign([{ transcript: "hey japan what do i owe" }], { isFinal: true })] }); });
    await page.waitForFunction((n) => document.querySelectorAll("#chat-history .message.user").length > n, before, { timeout: 10000 }).catch(() => {});
    await page.waitForTimeout(2500);
    check("wake word: 'Hey Tapan' (heard as 'hey japan') sends the request and it is answered", /what do i owe/.test(await text(page, "#chat-history")) && /50,000/.test(await lastAssistant(page)), await lastAssistant(page));
    await page.click("#wake-btn");

    // persistence
    await page.reload({ waitUntil: "networkidle" });
    await page.waitForFunction(() => /What is due i owe/.test(document.getElementById("chat-history").textContent), null, { timeout: 20000 }).catch(() => {});
    check("reload: the conversation and the unlock are remembered", /What is due i owe/.test(await text(page, "#chat-history")) && await page.locator("#auth-overlay.hidden").count() === 1);
    await page.click("#theme-btn"); await page.waitForTimeout(300);
    check("theme: switching works", (await page.evaluate(() => document.documentElement.getAttribute("data-theme"))) === "light");
    await shot(page, "light");
    check("desktop: no page errors", !page.errors.length, page.errors.join(" | "));
    await d.ctx.close();

    // ═════ phone ═════
    const m = await session(browser, { viewport: { width: 360, height: 740 }, isMobile: true, hasTouch: true, colorScheme: "dark" }, "phone");
    page = m.page;
    await unlock(page);
    await page.waitForFunction(() => /What is due i owe/.test(document.getElementById("chat-history").textContent), null, { timeout: 20000 });      // history first: a reply counted too early is an old one
    await page.waitForTimeout(500);
    await noSideways(page, "history on screen");
    // the quick-add box on the Work screen is exercised here
    await nav(page, "work");
    await page.getByRole("textbox", { name: "New task" }).fill("Quick phone task");
    await page.getByRole("textbox", { name: "New task" }).press("Enter");
    await page.waitForFunction(() => /Quick phone task/.test(document.getElementById("panel-work").textContent), null, { timeout: 10000 }).catch(() => {});
    check("phone: the quick-add box saves a task", (await api("/api/work")).body.tasks.some((t) => t.title === "Quick phone task"));
    await chat(page);
    const mb = await page.evaluate(() => ({ chat: document.getElementById("chat-history").getBoundingClientRect().bottom, composer: document.getElementById("composer").getBoundingClientRect().bottom, nav: document.getElementById("bottom-nav").getBoundingClientRect().top }));
    check("phone: the message box sits above the bottom bar", mb.composer <= mb.nav + 1 && mb.chat <= mb.composer, JSON.stringify(mb));
    await shot(page, "home");
    check("phone: chat works", /Hello from the test model/.test(await ask(page, "hello again", /test model/)));
    for (const [dest, expect] of [["today", /call mom|Reminders/i], ["money", /50,000/], ["work", /Send the demo report/], ["growth", /whole path/], ["skills", /Demo SQL/], ["history", /hello|owe/i], ["settings", /Status/]]) {
        await nav(page, dest);
        await page.waitForFunction(([id, src]) => new RegExp(src, "i").test(document.getElementById(id).textContent), [`panel-${dest}`, expect.source], { timeout: 12000 }).catch(() => {});
        check(`phone: ${dest} opens and shows its content`, expect.test(await text(page, `#panel-${dest}`)));
        await noSideways(page, dest); await shot(page, dest);
        await chat(page);
    }
    await page.setViewportSize({ width: 740, height: 360 });
    await page.waitForTimeout(600);
    await page.click('.bnav-btn[data-dest="more"]');
    await page.locator("#more-close").scrollIntoViewIfNeeded();
    check("phone sideways: the More menu scrolls to its Close button", await page.evaluate(() => { const r = document.getElementById("more-close").getBoundingClientRect(); return r.top >= 0 && r.bottom <= window.innerHeight + 1; }));
    await page.click("#more-close");
    await noSideways(page, "landscape");
    check("phone: no page errors", !page.errors.length, page.errors.join(" | "));

    // the AI refuses: honest basic mode, nothing changed (last, because it pauses the models for a while)
    const count = async () => (await api("/api/export")).body.counts;
    const was = await count();
    await llmMode("402");
    const basic = await ask(page, "Give me a briefing on my day", /basic mode/);
    check("no credit: the app says why, in basic mode, and still gives the day", /basic mode/.test(basic) && /out of credit/.test(basic) && /Good morning/.test(basic), basic);
    const spend = await ask(page, "I spent 500 on lunch", /basic mode/);
    const now = await count();
    check("no credit: nothing is written on a guess", /not changed anything/.test(spend) && now.ex_spend === was.ex_spend && now.reminders === was.reminders && now.financial_transactions === was.financial_transactions);
    await llmMode("ok");
    await chat(page);
    await page.waitForTimeout(95000);                       // the pause after "no credit" is 90 seconds
    check("recovery: chat works again by itself soon after the credit is back", /Hello from the test model/.test(await ask(page, "hello after the top up", /test model/)));

    await m.ctx.close();
    await browser.close();
    console.log(`\n${passes} passed, ${failures} failed`);
    console.log(failures ? "E2E FAILED" : "ALL END-TO-END CHECKS PASSED");
    process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); console.log("E2E FAILED (crashed)"); process.exit(1); });

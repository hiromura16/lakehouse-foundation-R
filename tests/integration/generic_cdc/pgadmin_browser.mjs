// 使い捨てpgAdminの匿名拒否とreader Query Toolをブラウザーで検査する。
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const require = createRequire(
  new URL("../duckdb-ui/package.json", import.meta.url),
);
const { chromium } = require("playwright");
const [, , endpoint, stage, email, wrongEndpoint] = process.argv;
const loopback = /^https:\/\/127\.0\.0\.1:[0-9]+$/;
if (!loopback.test(endpoint || "") || !loopback.test(wrongEndpoint || "") ||
    endpoint === wrongEndpoint) {
  throw new Error("FIXTURE_PGADMIN_LOOPBACK_REQUIRED");
}
const home = resolve(stage, "chromium-home");
const browser = await chromium.launch({
  headless: true,
  env: {
    ...process.env,
    HOME: home,
    XDG_CONFIG_HOME: resolve(home, ".config"),
    XDG_DATA_HOME: resolve(home, ".local/share"),
    XDG_CACHE_HOME: resolve(home, ".cache"),
  },
});
const context = await browser.newContext({ locale: "en-US" });
await context.route("**/*", async (route) => {
  const url = new URL(route.request().url());
  if (url.origin === endpoint) await route.continue();
  else await route.abort();
});
const page = await context.newPage();
const secret = (name) => readFileSync(resolve(stage, name), "utf8").trim();
// REL-9_19 Browser.uiloaded starts these requests asynchronously. Arm before
// the login click: even a fast response preceding /browser URL wait is seen.
function observeStartup(page, origin, timeoutMs = 25_000) {
  const responses = new Map([
    ["/browser/check_corrupted_db_file", { method: "GET", code: "CORRUPTION" }],
    ["/browser/master_password", { method: "POST", code: "MASTER" }],
  ]);
  let finish;
  const settled = new Promise((resolve) => { finish = resolve; });
  let failure = null;
  let stopped = false;
  const stop = () => {
    stopped = true;
    clearTimeout(timer);
    page.off("response", onResponse);
  };
  const fail = (code) => {
    failure ??= code;
    finish();
  };
  const onResponse = async (response) => {
    const url = new URL(response.url());
    const entry = responses.get(url.pathname);
    if (url.origin !== origin || url.search || !entry ||
        response.request().method() !== entry.method) return;
    if (entry.seen) {
      fail("AMBIGUOUS");
      return;
    }
    entry.seen = true;
    try {
      if (response.status() !== 200 ||
          response.headers()["content-type"] !== "application/json") {
        fail(entry.code + "_HTTP_UNVERIFIED");
        return;
      }
      const body = await response.json();
      // make_json_response emits data="" for no corruption, not null.
      const healthy = body?.success === 1 && body.errormsg === "" &&
        body.info === "" && body.result === null &&
        (entry.code === "CORRUPTION" ? body.data === "" :
          body.data?.present === true && body.data.errmsg === null &&
          body.data.keyring_name === "" && body.data.master_password_hook === false &&
          body.data.is_error === false);
      if (!healthy) {
        fail(entry.code + "_RESPONSE_UNVERIFIED");
        return;
      }
      entry.healthy = true;
      if ([...responses.values()].every((state) => state.healthy)) finish();
    } catch {
      fail(entry.code + "_RESPONSE_UNVERIFIED");
    }
  };
  const timer = setTimeout(() => fail("READINESS_TIMEOUT"), timeoutMs);
  page.on("response", onResponse);
  return {
    stop,
    wait: async () => {
      await settled;
      if (stopped) return "CANCELED";
      stop();
      return failure ?? "HEALTHY";
    },
  };
}
const dialogTitles = [
  ["Connect to Server", "CONNECT_TO_SERVER"],
  ["Connect to server.", "CONNECT_ERROR_PROMPT"],
  ["Connection lost", "CONNECTION_LOST"],
  ["Connection Lost", "CONNECTION_LOST"],
  ["Set Master Password", "MASTER_SET"],
  ["Unlock Saved Passwords", "MASTER_UNLOCK"],
  ["Migrate Saved Passwords", "MASTER_MIGRATE"],
  ["Reset Master Password", "MASTER_RESET"],
  ["Migration successful", "MIGRATION_SUCCESS"],
  ["Migration failed", "MIGRATION_FAILURE"],
  ["Warning", "WARNING"],
  ["Error", "ERROR"],
];
const pendingDialogSelector = ".MuiDialog-root:visible, [role='dialog']:visible";
function classifyPendingDialog(nodes, titlesAllowlist) {
  // MUI wrapper and its dialog paper are two nodes for the same modal.
  const roots = new Set(nodes.map((node) => node.closest(".MuiDialog-root") ?? node));
  if (roots.size !== 1) return roots.size ? "AMBIGUOUS" : "NO_LONGER_VISIBLE";
  const [root] = roots;
  const titles = root.querySelectorAll(".modal-drag-area");
  if (titles.length !== 1) return titles.length ? "AMBIGUOUS" : "NO_TITLE";
  return new Map(titlesAllowlist).get(titles[0].textContent.trim()) ?? "UNRECOGNIZED";
}
const readerName = "Synthetic CDC Reader";
const readerRole = "foundation_r_cdc_control_reader";
const readerDatabase = "foundation_r_cdc_control";
function readerEvidence(responseUrl, origin, method, status, body) {
  const url = new URL(responseUrl);
  if (url.origin !== origin || url.search) return null;
  const node = /^\/browser\/server_group\/children\/([1-9]\d*)\/?$/.exec(url.pathname);
  const connect = /^\/browser\/server\/connect\/([1-9]\d*)\/([1-9]\d*)$/.exec(url.pathname);
  if (method === "GET" && status === 200 && node && body?.success === 1 &&
      Array.isArray(body.data) && body.data.length === 1) {
    const row = body.data[0];
    if (row?._type === "server" && row.label === readerName &&
        row.host === "catalog-db-control-admin" && row.port === 5432 &&
        row.db === readerDatabase &&
        row.username === readerRole && row.is_password_saved === false &&
        row.shared === false && String(row._pid) === node[1] &&
        /^[1-9]\d*$/.test(row._id) && row.id === "server_" + row._id) {
      return { type: "node", group: node[1], id: String(row._id) };
    }
  }
  if (method === "POST" && status === 428 && connect && body?.success === 0) {
    const prompt = body.result;
    if (String(prompt?.sid) === connect[2] && prompt.server_label === readerName &&
        prompt.username === readerRole && prompt.prompt_password === true &&
        prompt.allow_save_password === false && prompt.errmsg === null &&
        prompt.service === null && !Object.hasOwn(prompt, "prompt_tunnel_password")) {
      return { type: "challenge", group: connect[1], id: connect[2], path: url.pathname };
    }
  }
  return null;
}
function captureReaderEvidence(page, origin) {
  const pending = new Set();
  const records = [];
  let invalid = false;
  const onResponse = (response) => {
    const url = new URL(response.url());
    if (url.origin !== origin ||
        !/^\/browser\/(server_group\/children|server\/connect)\//.test(url.pathname) ||
        !([200, 428].includes(response.status()))) return;
    if (response.headers()["content-type"] !== "application/json") {
      invalid = true;
      return;
    }
    if (records.length + pending.size >= 16) {
      invalid = true;
      return;
    }
    const task = response.json().then((body) => {
      const value = readerEvidence(response.url(), origin, response.request().method(),
        response.status(), body);
      if (value) records.push(value);
      else if (response.status() === 428) invalid = true;
    }).catch(() => { invalid = true; });
    pending.add(task);
    task.finally(() => pending.delete(task));
  };
  page.on("response", onResponse);
  return {
    stop: () => page.off("response", onResponse),
    async expectedChallenge() {
      const ready = await new Promise((resolve) => {
        const timer = setTimeout(() => resolve(false), 3_000);
        Promise.allSettled([...pending]).then(() => {
          clearTimeout(timer);
          resolve(true);
        });
      });
      // Duplicate evidence for the same request is ambiguous rather than a replay cue.
      const nodes = records.filter((item) => item.type === "node");
      const challenges = records.filter((item) => item.type === "challenge");
      if (!ready || invalid || pending.size || nodes.length !== 1 || challenges.length !== 1 ||
          nodes[0].id !== challenges[0].id || nodes[0].group !== challenges[0].group) return null;
      return challenges[0];
    },
  };
}
// pgAdmin 9.19's Axios 1.20.0 transport converts its password-only FormData
// to JSON because getApiInstance sets Content-Type: application/json.
// The single canonical byte sequence excludes duplicate/extra/save fields.
function guardReaderSubmit(endpoint, path, expectedPassword) {
  const expected = Buffer.from(JSON.stringify({ password: expectedPassword }), "utf8");
  let submitted = false;
  let rejected = null;
  const protect = async (route) => {
    const request = route.request();
    const method = request.method();
    const url = new URL(request.url());
    const body = request.postDataBuffer();
    const deny = (reason) => {
      rejected ??= reason;
      return route.abort();
    };
    if (url.origin !== endpoint) return deny("ORIGIN");
    if (method === "GET" || method === "HEAD") {
      return body === null ? route.fallback() : deny("SAFE_METHOD_BODY");
    }
    if (method !== "POST") return deny("METHOD");
    if (url.pathname !== path || url.search) return deny("ROUTE");
    if (submitted || rejected) return deny("DUPLICATE_OR_PREVIOUSLY_REJECTED");
    if (request.headers()["content-type"] !== "application/json") return deny("CONTENT_TYPE");
    if (!body || body.length > 4096 || !body.equals(expected)) return deny("BODY_UNVERIFIED");
    // No await before setting the single-submit marker.
    submitted = true;
    return route.fallback();
  };
  return {
    protect,
    verified: () => submitted && rejected === null,
    diagnostic: () => rejected ?? (submitted ? "FORWARDED" : "NOT_OBSERVED"),
  };
}
let readerCapture;
let startup;
let phase = "wrong-certificate";
try {
  // Probe the unrelated certificate before reading either login password.
  const wrongContext = await browser.newContext();
  try {
    const wrong = await wrongContext.newPage();
    let rejected = false;
    try {
      await wrong.goto(wrongEndpoint + "/", { timeout: 15_000 });
    } catch (error) {
      rejected = /\bnet::ERR_CERT_AUTHORITY_INVALID\b/.test(error.message);
    }
    if (!rejected) throw new Error("FIXTURE_PGADMIN_WRONG_CERT_NOT_REFUSED");
  } finally {
    await wrongContext.close();
  }
  console.log("GENERIC_CDC_PGADMIN_BROWSER_WRONG_CERT_REJECTED");
  phase = "anonymous";

  await page.goto(endpoint + "/browser/", { waitUntil: "domcontentloaded" });
  if (!new URL(page.url()).pathname.includes("/login")) {
    throw new Error("FIXTURE_PGADMIN_ANONYMOUS_ACCESS");
  }
  console.log("GENERIC_CDC_PGADMIN_BROWSER_PINNED_CERT_TRUSTED");
  phase = "sign-in";
  await page.locator('input[name="email"]').fill(email);
  await page.locator('input[name="password"]').fill(secret("pgadmin.password"));
  startup = observeStartup(page, endpoint);
  readerCapture = captureReaderEvidence(page, endpoint);
  await page.locator('button[type="submit"], input[type="submit"]').first().click();
  await page.waitForURL((url) => url.origin === endpoint && /^\/browser\/?$/.test(url.pathname));
  phase = "browser-startup-readiness";
  const startupState = await startup.wait();
  console.log("GENERIC_CDC_PGADMIN_BROWSER_STARTUP=" + startupState);
  if (startupState !== "HEALTHY") throw new Error("FIXTURE_PGADMIN_STARTUP_UNVERIFIED");
  const expectNoDialog = async () => {
    const pending = page.locator(pendingDialogSelector);
    if (await pending.count()) {
      console.error("GENERIC_CDC_PGADMIN_BROWSER_STARTUP_DIALOG=PENDING");
      const kind = await pending.evaluateAll(classifyPendingDialog, dialogTitles)
        .catch(() => "UNAVAILABLE");
      console.error("GENERIC_CDC_PGADMIN_BROWSER_PENDING_DIALOG_KIND=" + kind);
      throw new Error("FIXTURE_PGADMIN_STARTUP_DIALOG_PENDING");
    }
  };
  await expectNoDialog();
  // pgAdmin 9.19 regresses this tree path group → reader server → Databases.
  const explorer = page.locator("#id-object-explorer");
  const treeText = (label) => explorer.locator(
    `xpath=.//span[starts-with(text(), '${label}')]`,
  ).first();
  const opened = (label) => explorer.locator(
    `xpath=.//i[@class='directory-toggle open']/following-sibling::span//span[starts-with(text(), '${label}')]`,
  ).first();
  const expand = async (label, child) => {
    const node = treeText(label);
    await node.waitFor({ state: "visible", timeout: 20_000 });
    if (!(await opened(label).isVisible())) {
      await node.dblclick({ timeout: 15_000 });
    }
    await treeText(child).waitFor({ state: "visible", timeout: 20_000 });
  };
  phase = "reader-server-group";
  await expand("Synthetic CDC Sources", "Synthetic CDC Reader");
  console.log("GENERIC_CDC_PGADMIN_BROWSER_SERVER_TREE_READY");
  phase = "reader-server-connect-precheck";
  // pgAdmin 9.19 FileTreeX toggles a directory on one click of its chevron.
  // The label is only identity; its entire hit box need not receive events.
  const reader = explorer.locator(".file-entry.directory").filter({
    has: page.locator(".file-name").getByText(readerName, { exact: true }),
  });
  const chevron = reader.locator(":scope > i.directory-toggle:not(.open)");
  const dialog = page.getByRole("dialog").filter({
    has: page.getByText("Connect to Server", { exact: true }),
  });
  const prompt = dialog.getByText(
    `Please enter the password for the user '${readerRole}' to connect the server - "${readerName}"`,
    { exact: true },
  );
  // An already open target has no password dialog and must never read a secret.
  const databases = treeText("Databases");
  const existingPrompt = await page.locator(pendingDialogSelector).count() > 0;
  if (!existingPrompt && !(await opened(readerName).isVisible() && await databases.isVisible())) {
    phase = "reader-server-connect-action";
    try {
      if (await chevron.count() !== 1) {
        throw new Error("FIXTURE_PGADMIN_READER_CHEVRON_UNVERIFIED");
      }
      await chevron.click({ timeout: 10_000 });
    } catch (error) {
      let reason = "ACTION_UNDETERMINED";
      // 固定版の既知ダイアログだけを探し、本文・DOM・例外は出力しない。
      const master = page.getByRole("dialog").filter({
        has: page.getByText("Set Master Password", { exact: true }),
      });
      const detail = typeof error?.message === "string" ? error.message : "";
      if (!page.isClosed() &&
          await master.isVisible().catch(() => false)) {
        reason = "MASTER_PASSWORD_DIALOG";
      } else if (detail === "FIXTURE_PGADMIN_READER_CHEVRON_UNVERIFIED") {
        reason = "READER_CHEVRON_UNVERIFIED";
      } else if (page.isClosed()) {
        reason = "BROWSER_PAGE_CLOSED";
      } else if (/intercepts pointer events/i.test(detail)) {
        reason = "POINTER_INTERCEPTED";
        // 現在の中心ヒットだけを固定分類する。失敗時の要素と同一とは限らない。
        // DOM本文、属性、座標、元のPlaywrightエラーは公開しない。
        const [center, titleCode] = await chevron.evaluate((target, titlesAllowlist) => {
          const outcome = (surface, title = "NONE") => [surface, title];
          const box = target.getBoundingClientRect();
          const x = box.left + box.width / 2;
          const y = box.top + box.height / 2;
          if (box.width < 1 || box.height < 1 || x < 0 || y < 0 ||
              x >= innerWidth || y >= innerHeight) return outcome("OUT_OF_VIEW");
          const hit = document.elementFromPoint(x, y);
          if (!hit) return outcome("NO_HIT");
          if (target === hit || target.contains(hit)) return outcome("TARGET_CLEAR_NOW");
          const dialogRoot = hit.closest(".MuiDialog-root");
          const dialogContent = hit.closest("[role='dialog']");
          const backdrop = hit.closest(".MuiBackdrop-root");
          if (dialogRoot || dialogContent || backdrop) {
            // REL-9_19 の ModalProvider が描画する見出しだけを照合する。
            // 画面本文・未知の見出し・接続名・例外は返さない。
            const scope = dialogRoot ?? dialogContent ?? backdrop;
            const known = new Map(titlesAllowlist);
            const titles = scope.querySelectorAll(".modal-drag-area");
            let title = "UNRECOGNIZED";
            if (titles.length === 1) {
              title = known.get(titles[0].textContent.trim()) ?? "UNRECOGNIZED";
            } else if (titles.length > 1) {
              title = "AMBIGUOUS";
            } else {
              title = "NO_TITLE";
            }
            const surface = dialogContent ? "DIALOG_CONTENT" :
              backdrop ? "MUI_BACKDROP" : "DIALOG_FRAME";
            return outcome(surface, title);
          }
          if (hit.closest("[role='menu']")) return outcome("MENU");
          if (hit.closest("[role='alert']")) return outcome("ALERT");
          if (hit.closest("#id-object-explorer .file-entry")) {
            return outcome(target.parentElement?.contains(hit)
              ? "SAME_TREE_ROW" : "OTHER_TREE_ROW");
          }
          if (hit.closest("#id-object-explorer")) return outcome("EXPLORER_SURFACE");
          if (hit.closest("iframe")) return outcome("FRAME");
          return outcome("OTHER_SURFACE");
        }, dialogTitles, { timeout: 1_500 }).catch(() => ["UNAVAILABLE", "NONE"]);
        console.error("GENERIC_CDC_PGADMIN_BROWSER_CENTER=" + center);
        if (titleCode !== "NONE") {
          console.error("GENERIC_CDC_PGADMIN_BROWSER_DIALOG=" + titleCode);
        }
      } else if (/element is not stable/i.test(detail)) {
        reason = "TREE_NODE_NOT_STABLE";
      } else if (/element was detached|element is not attached/i.test(detail)) {
        reason = "TREE_NODE_DETACHED";
      } else if (/element is not visible/i.test(detail)) {
        reason = "TREE_NODE_NOT_VISIBLE";
      } else if (error?.name === "TimeoutError") {
        reason = "ACTION_TIMEOUT";
      }
      console.error("GENERIC_CDC_PGADMIN_BROWSER_CONNECT_ACTION=" + reason);
      throw new Error("FIXTURE_PGADMIN_READER_CONNECT_ACTION_FAILED");
    }
    phase = "reader-connect-outcome";
    await Promise.any([
      dialog.waitFor({ state: "visible", timeout: 20_000 }),
      databases.waitFor({ state: "visible", timeout: 20_000 }),
    ]);
  }
  if (existingPrompt || await dialog.isVisible()) {
    phase = "reader-password-identity";
    const kind = await page.locator(pendingDialogSelector)
      .evaluateAll(classifyPendingDialog, dialogTitles);
    if (kind !== "CONNECT_TO_SERVER") {
      console.error("GENERIC_CDC_PGADMIN_BROWSER_PENDING_DIALOG_KIND=" + kind);
      throw new Error("FIXTURE_PGADMIN_READER_DIALOG_UNVERIFIED");
    }
    await prompt.waitFor({ state: "visible", timeout: 8_000 });
    const field = dialog.locator('input[type="password"]:visible');
    const submit = dialog.getByRole("button", { name: "OK", exact: true })
      .and(dialog.locator('button[data-test="save"]'));
    phase = "reader-password-controls";
    await field.waitFor({ state: "visible", timeout: 8_000 });
    await submit.waitFor({ state: "visible", timeout: 8_000 });
    const current = new URL(page.url());
    if (current.origin !== endpoint || !/^\/browser\/?$/.test(current.pathname) ||
        await dialog.count() !== 1 || await prompt.count() !== 1 ||
        await field.count() !== 1 || await submit.count() !== 1) {
      throw new Error("FIXTURE_PGADMIN_READER_DIALOG_UNVERIFIED");
    }
    const challenge = await readerCapture.expectedChallenge();
    const submitAt = new URL(page.url());
    if (!challenge || await dialog.count() !== 1 || await prompt.count() !== 1 ||
        !(await prompt.isVisible()) || await field.count() !== 1 || await submit.count() !== 1 ||
        submitAt.origin !== endpoint || !/^\/browser\/?$/.test(submitAt.pathname)) {
      throw new Error("FIXTURE_PGADMIN_READER_IDENTITY_UNVERIFIED");
    }
    console.log(existingPrompt ? "GENERIC_CDC_PGADMIN_BROWSER_READER_PREOPEN_VERIFIED" :
      "GENERIC_CDC_PGADMIN_BROWSER_READER_DIALOG_VERIFIED");
    phase = "reader-password-submit";
    const password = secret("control-reader.password");
    const submission = guardReaderSubmit(endpoint, challenge.path, password);
    const { protect } = submission;
    await page.route("**/*", protect);
    let responseState = "NOT_OBSERVED";
    try {
      const response = page.waitForResponse((candidate) =>
        candidate.request().method() === "POST" &&
        candidate.url() === endpoint + challenge.path, { timeout: 12_000 });
      // Observe rejection even if the attempted UI submission itself fails.
      response.catch(() => {});
      await field.fill(password, { timeout: 8_000 });
      await submit.click({ timeout: 8_000 });
      const status = (await response).status();
      responseState = status === 200 ? "HTTP_OK" : status >= 500 ? "SERVER_ERROR" :
        status >= 400 ? "CLIENT_ERROR" : "OTHER_STATUS";
      if (responseState !== "HTTP_OK" || !submission.verified()) {
        throw new Error("FIXTURE_PGADMIN_READER_SUBMIT_UNVERIFIED");
      }
    } catch (error) {
      console.error("GENERIC_CDC_PGADMIN_BROWSER_SUBMIT_GUARD=" + submission.diagnostic());
      console.error("GENERIC_CDC_PGADMIN_BROWSER_SUBMIT_RESPONSE=" + responseState);
      throw error;
    } finally {
      await page.unroute("**/*", protect);
    }
  } else {
    phase = "reader-already-connected";
    if (!(await opened(readerName).isVisible() && await databases.isVisible())) {
      throw new Error("FIXTURE_PGADMIN_READER_OPEN_UNVERIFIED");
    }
    console.log("GENERIC_CDC_PGADMIN_BROWSER_READER_OPEN_NO_SECRET");
  }
  phase = "reader-databases-tree";
  await expand("Databases", "foundation_r_cdc_control");
  console.log("GENERIC_CDC_PGADMIN_BROWSER_READER_DATABASE_READY");
  phase = "reader-query-tool";
  await treeText("foundation_r_cdc_control").click({ timeout: 15_000 });
  await page.locator('button[aria-label="Query Tool"]:not(:disabled)').click(
    { timeout: 15_000 },
  );
  const tool = page.frameLocator("iframe").first();
  const editor = tool.locator('#sqleditor-container #id-query .cm-content');
  const execute = tool.locator('button[data-label="Execute script"]');
  const run = async (statement) => {
    await editor.click({ timeout: 25_000 });
    await editor.press("ControlOrMeta+a");
    await page.keyboard.insertText(statement);
    await execute.click({ timeout: 15_000 });
  };
  phase = "reader-select";
  await run(
    "SELECT 'cdc_reader_fixture_ok' AS evidence, current_user, current_database(), count(*) FROM cdc_control.cdc_sources",
  );
  const grid = tool.locator("#id-dataoutput");
  for (const expected of [
    "cdc_reader_fixture_ok",
    "foundation_r_cdc_control_reader",
    "foundation_r_cdc_control",
  ]) {
    await grid.getByRole("gridcell", { name: expected, exact: true }).waitFor(
      { timeout: 25_000 },
    );
  }
  console.log("GENERIC_CDC_PGADMIN_BROWSER_READER_SELECT_PASS");
  const messages = tool.locator("div.dock-box div[title*='Messages']").first();
  phase = "reader-ddl-denied";
  await run("CREATE TABLE cdc_control.ui_write_probe (value integer)");
  await messages.click({ timeout: 15_000 });
  await tool.locator("#id-messages").filter(
    { hasText: /permission denied for schema cdc_control/i },
  ).waitFor({ timeout: 25_000 });
  console.log("GENERIC_CDC_PGADMIN_BROWSER_READER_DDL_DENIED");
  phase = "reader-dml-denied";
  await run("UPDATE cdc_control.cdc_sources SET source_id=source_id WHERE false");
  await messages.click({ timeout: 15_000 });
  await tool.locator("#id-messages").filter(
    { hasText: /permission denied for table cdc_sources/i },
  ).waitFor({ timeout: 25_000 });
  console.log("GENERIC_CDC_PGADMIN_BROWSER_PASS");
} catch {
  console.error("GENERIC_CDC_PGADMIN_BROWSER_FAIL phase=" + phase);
  process.exitCode = 1;
} finally {
  startup?.stop();
  readerCapture?.stop();
  await browser.close();
}

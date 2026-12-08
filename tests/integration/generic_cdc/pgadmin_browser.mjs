// 使い捨てpgAdminの匿名拒否とreader Query Toolをブラウザーで検査する。
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const require = createRequire(
  new URL("../duckdb-ui/package.json", import.meta.url),
);
const { chromium } = require("playwright");
const [, , endpoint, stage, email] = process.argv;
if (!/^https:\/\/127\.0\.0\.1:[0-9]+$/.test(endpoint || "")) {
  throw new Error("FIXTURE_PGADMIN_LOOPBACK_REQUIRED");
}
const browser = await chromium.launch({ headless: true });
// このコンテキストだけが、合成用1日証明書を使う。
const context = await browser.newContext({ ignoreHTTPSErrors: true });
await context.route("**/*", async (route) => {
  const url = new URL(route.request().url());
  if (url.origin === endpoint) await route.continue();
  else await route.abort();
});
const page = await context.newPage();
const secret = (name) => readFileSync(resolve(stage, name), "utf8").trim();
let phase = "anonymous";
try {
  await page.goto(endpoint + "/browser/", { waitUntil: "domcontentloaded" });
  if (!new URL(page.url()).pathname.includes("/login")) {
    throw new Error("FIXTURE_PGADMIN_ANONYMOUS_ACCESS");
  }
  phase = "sign-in";
  await page.locator('input[name="email"]').fill(email);
  await page.locator('input[name="password"]').fill(secret("pgadmin.password"));
  await page.locator('button[type="submit"], input[type="submit"]').first().click();
  await page.waitForURL((url) => url.pathname.includes("/browser"));
  phase = "reader-connect";
  const reader = page.getByText("Synthetic CDC Reader", { exact: true }).first();
  await reader.dblclick({ timeout: 20_000 });
  await page.locator('input[type="password"]').last().fill(
    secret("control-reader.password"),
    { timeout: 15_000 },
  );
  await page.getByRole("button", { name: /^(OK|Connect)$/i }).last().click();
  const database = page.getByText("foundation_r_cdc_control", { exact: true }).last();
  await database.click({ button: "right", timeout: 20_000 });
  await page.getByText("Query Tool", { exact: true }).last().click();
  phase = "reader-select";
  const tool = page.frameLocator("iframe").last();
  const editor = tool.locator('.cm-content[contenteditable="true"]').first();
  const run = async (statement) => {
    await editor.click({ timeout: 25_000 });
    await page.keyboard.press("ControlOrMeta+a");
    await page.keyboard.insertText(statement);
    await page.keyboard.press("F5");
  };
  await run("SELECT 'cdc_reader_fixture_ok' AS evidence");
  await tool.getByText("cdc_reader_fixture_ok", { exact: true }).last().waitFor(
    { timeout: 25_000 },
  );
  phase = "reader-ddl-denied";
  await run("CREATE TABLE cdc_control.ui_write_probe (value integer)");
  await tool.getByText(/permission denied|42501/i).first().waitFor(
    { timeout: 25_000 },
  );
  phase = "reader-dml-denied";
  await run("UPDATE cdc_control.cdc_sources SET source_id=source_id WHERE false");
  await tool.getByText(/permission denied|42501/i).first().waitFor(
    { timeout: 25_000 },
  );
  console.log("GENERIC_CDC_PGADMIN_BROWSER_PASS");
} catch {
  console.error("GENERIC_CDC_PGADMIN_BROWSER_FAIL phase=" + phase);
  process.exitCode = 1;
} finally {
  await browser.close();
}

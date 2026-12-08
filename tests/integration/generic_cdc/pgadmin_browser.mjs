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
  await page.locator('button[type="submit"], input[type="submit"]').first().click();
  await page.waitForURL((url) => url.pathname.includes("/browser"));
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
  phase = "reader-password-dialog";
  await treeText("Synthetic CDC Reader").dblclick({ timeout: 10_000 });
  await page.getByText(
    /Please enter the password for the user .*foundation_r_cdc_control_reader.*Synthetic CDC Reader/,
  ).waitFor({ timeout: 15_000 });
  await page.locator('input[type="password"]:visible').fill(
    secret("control-reader.password"), { timeout: 10_000 },
  );
  await page.getByRole("button", { name: "OK", exact: true }).click(
    { timeout: 10_000 },
  );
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
  await browser.close();
}

import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const origin = 'http://127.0.0.1:18514';
const notebookName = 'Foundation R Synthetic QA';
const sql = 'SELECT event_day, units FROM published.gold.daily_totals ORDER BY event_day;';
const planSql = 'EXPLAIN ANALYZE SELECT sum(units) FROM published.gold.daily_totals;';
// 拡張 181-b19dfd587f の SuccessResult は解析の成否を独立に持つ。
// BinarySerializerのフィールド100（uint16 little-endian）の値がtrue。
const successResult = Buffer.from([100, 0, 1]);

async function requireSqlSuccess(response, phase) {
  assert.ok(response.ok(), phase + ': HTTP');
  assert.equal(await response.finished(), null, phase + ': response incomplete');
  const contentType = response.headers()['content-type'] ?? '';
  assert.ok(contentType.startsWith('application/octet-stream'), phase + ': response type');
  const result = await response.body();
  assert.ok(result.subarray(0, successResult.length).equals(successResult), phase + ': SQL not successful');
}
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  // 外部の設定・解析・サインインへブラウザーから直接通信させない。
  await page.route('**/*', route => new URL(route.request().url()).origin === origin
    ? route.continue()
    : route.abort());
  const identity = await page.request.get(origin + '/info');
  assert.equal(identity.status(), 200);
  assert.equal(identity.headers()['x-duckdb-version'], 'v2.0.1');
  assert.equal(identity.headers()['x-duckdb-platform'], 'linux_amd64');
  assert.equal(identity.headers()['x-duckdb-ui-extension-version'], '181-b19dfd587f');
  assert.equal(identity.headers()['access-control-allow-origin'], undefined);
  const rejected = await page.request.get(origin + '/info', {
    headers: { Origin: 'http://different.invalid' },
  });
  assert.equal(rejected.status(), 403);
  const tokenRejected = await page.request.get(origin + '/localToken', {
    headers: { Referer: 'http://different.invalid/' },
  });
  assert.equal(tokenRejected.status(), 401);
  assert.equal(await tokenRejected.text(), '');
  await page.goto(origin + '/');
  await page.getByRole('button', { name: /attached databases/i }).waitFor();
  const mode = process.argv[2];
  if (mode === 'resume') {
    // 新しいブラウザーでも同じサーバー側の Notebook が復元される。
    const editor = page.locator('.cm-content:visible').filter({ hasText: planSql }).first();
    const savedTitle = page.getByText(notebookName, { exact: true }).first();
    await editor.or(savedTitle).first().waitFor({ timeout: 30000 });
    if (!await editor.isVisible()) await savedTitle.click();
    await editor.waitFor({ timeout: 30000 });
    console.log('公式 UI: 再起動後の Notebook 復元 OK');
  } else {
    const onboarding = page.getByRole('button', { name: 'Or give me an empty notebook' });
    const blank = page.getByRole('button', { name: 'Blank Notebook' });
    await onboarding.or(blank).first().click();
    const addCell = page.getByRole('button', { name: 'Add Cell', exact: true }).last();
    await addCell.click();
    const editor = page.locator('.cm-content[contenteditable]').last();
    await editor.fill(sql);
    await page.getByRole('button', { name: 'Run', exact: true }).last().click();
    await page.getByText('2026-01-03', { exact: true }).waitFor();
    await page.getByText('29', { exact: true }).waitFor();
    await editor.fill(planSql);
    await page.getByRole('button', { name: 'Run', exact: true }).last().click();
    await page.getByText(/Row Groups Scanned|Query Profiling Information|analyzed_plan/).first().waitFor();
    // 別の自動保存と区別し、この内容をINSERTした同一接続のCOMMITと
    // current_notebook_idの保存が完了するまでブラウザーを閉じない。
    let connection;
    let version;
    let commit;
    const checkpoint = page.waitForResponse(response => {
      const request = response.request();
      if (response.url() !== origin + '/ddb/run' || request.method() !== 'POST') return false;
      const body = (request.postData() ?? '').trim();
      const writer = request.headers()['x-duckdb-ui-connection-name'];
      if (!version && writer && /^INSERT INTO _duckdb_ui\.main\.notebook_versions\b/i.test(body)
          && body.includes(notebookName) && body.includes(planSql)) {
        connection = writer;
        version = response;
      } else if (writer && writer === connection) {
        if (!commit && /^COMMIT(?: TRANSACTION)?;?$/i.test(body)) {
          commit = response;
        } else if (commit && /^INSERT INTO _duckdb_ui\.main\.current_notebook_id\b/i.test(body)) {
          return true;
        }
      }
      return false;
    });
    await page.getByRole('button', { name: 'Notebook actions' }).click();
    await page.getByRole('menuitem', { name: 'Rename' }).click();
    const title = page.getByTestId('document-title-input');
    await title.fill(notebookName);
    await title.press('Enter');
    const currentNotebook = await checkpoint;
    await requireSqlSuccess(version, 'Notebook version');
    await requireSqlSuccess(commit, 'Notebook commit');
    await requireSqlSuccess(currentNotebook, 'Current notebook');
    console.log('公式 UI: SQL 結果・実行計画・Notebook コミットと現在位置保存 OK');
  }
} finally {
  await browser.close();
}

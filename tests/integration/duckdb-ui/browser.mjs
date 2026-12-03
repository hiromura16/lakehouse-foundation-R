import assert from 'node:assert/strict';
import { chromium } from 'playwright';

const origin = 'http://127.0.0.1:18514';
const notebookName = 'Foundation R Synthetic QA';
const sql = 'SELECT event_day, units FROM published.gold.daily_totals ORDER BY event_day;';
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
    const editor = page.locator('.cm-content').filter({ hasText: 'published.gold.daily_totals' }).first();
    if (!await editor.isVisible()) {
      await page.getByText(notebookName, { exact: true }).first().click();
    }
    await page.locator('.cm-content').filter({ hasText: 'published.gold.daily_totals' })
      .first().waitFor({ timeout: 30000 });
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
    await editor.fill('EXPLAIN ANALYZE SELECT sum(units) FROM published.gold.daily_totals;');
    await page.getByRole('button', { name: 'Run', exact: true }).last().click();
    await page.getByText(/Row Groups Scanned|Query Profiling Information|analyzed_plan/).first().waitFor();
    // Notebook 名を付け、公式 UI が実際に内容を保存する要求を待つ。
    const save = page.waitForResponse(response => {
      const body = response.request().postData() ?? '';
      return response.url() === origin + '/ddb/run' && response.ok()
        && body.includes('INSERT INTO _duckdb_ui.main.notebook_versions')
        && body.includes('published.gold.daily_totals') && body.includes('EXPLAIN ANALYZE');
    });
    await page.getByRole('button', { name: 'Notebook actions' }).click();
    await page.getByRole('menuitem', { name: 'Rename' }).click();
    const title = page.getByTestId('document-title-input');
    await title.fill(notebookName);
    await title.press('Enter');
    const saved = await save;
    assert.equal(await saved.finished(), null);
    console.log('公式 UI: SQL 結果・実行計画・Notebook 保存 OK');
  }
} finally {
  await browser.close();
}

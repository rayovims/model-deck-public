import { chromium, webkit, expect } from '@playwright/test';
import { createDeckFixture } from './fixtures.mjs';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';

await mkdir('.test-output', { recursive: true });
for (const { name, type, viewport } of [
  { name: 'desktop', type: chromium, viewport: { width: 1440, height: 1000 } },
  { name: 'phone', type: webkit, viewport: { width: 375, height: 812 } },
]) {
  const browser = await type.launch({
    headless: true,
    ...(name === 'desktop' ? { channel: 'chrome' } : {}),
  });
  const page = await browser.newPage({
    viewport,
    ...(name === 'phone' ? { isMobile: true, hasTouch: true } : {}),
  });
  const fixture = createDeckFixture();
  const errors = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('**/api/deck/**', fixture.route);
  const now = fixture.clock();
  const trace = (id, count, status = 'completed') => ({
    id: id.toString(16).padStart(24, '0'),
    model: fixture.model,
    source: 'personal',
    status,
    startedAt: now - 60 - id,
    updatedAt: now,
    completedAt: status === 'completed' ? now - id : null,
    cold: false,
    promptTokens: 200,
    completionTokens: count,
    ttftMs: 100,
    decodeTps: 20,
    promptTps: 2000,
    promptProgress: null,
    finishReason: null,
    error: null,
    endpoint: '/v1/chat/completions',
  });
  fixture.traces.push(trace(1, 100), trace(2, 50), trace(3, 10, 'generating'));
  async function navigate(label) {
    await page
      .getByRole('button', { name: label, exact: true })
      .first()
      .click();
  }
  try {
    await page.goto(
      (process.env.E2E_BASE || 'http://localhost:4310') + '/?view=discover',
    );
    await expect(page.locator('.hub-row')).toHaveCount(1);
    await navigate('Developer');
    await expect(page.getByLabel('Session output tokens')).toHaveText('160');
    await expect(page.locator('.request-table tbody tr')).toHaveCount(3);
    assert.equal(
      await page.getByRole('button', { name: 'Clear request history' }).count(),
      0,
    );
    fixture.flags.sessionStartError = true;
    await page.getByRole('button', { name: 'Start new session' }).click();
    await expect(
      page.getByText('The session could not be started. Try again.'),
    ).toBeVisible();
    await expect(page.getByLabel('Session output tokens')).toHaveText('160');
    fixture.flags.sessionStartError = false;
    await page.getByRole('button', { name: 'Start new session' }).click();
    await expect(page.getByLabel('History session')).toContainText('Session 2');
    await expect(page.getByLabel('Session output tokens')).toHaveText('0');
    await expect(page.locator('.request-table tbody tr')).toHaveCount(0);
    fixture.traces[2].completionTokens = 20;
    fixture.traces[2].status = 'completed';
    fixture.traces[2].completedAt = fixture.clock();
    await page.getByLabel('History session').click();
    await page.getByRole('option', { name: 'Session 1', exact: true }).click();
    await expect(page.getByLabel('Session output tokens')).toHaveText('170');
    await expect(page.locator('.request-table tbody tr')).toHaveCount(3);
    fixture.flags.requestOffline = true;
    await expect(
      page.getByText('The machine connection ended. Retry shortly.').first(),
    ).toBeVisible({ timeout: 10000 });
    fixture.flags.requestOffline = false;
    await expect(
      page.getByText('The machine connection ended. Retry shortly.'),
    ).toHaveCount(0, { timeout: 10000 });
    // Developer stays mounted through a feed outage, so the chosen session holds.
    await expect(page.getByLabel('History session')).toContainText('Session 1');
    await expect(page.getByLabel('Session output tokens')).toHaveText('170');
    await page.reload();
    await expect(
      page.getByRole('heading', { name: 'Developer', exact: true }),
    ).toBeVisible();
    await expect(page.getByLabel('History session')).toContainText('Session 2');
    fixture.traces.push(trace(4, 25));
    await expect(page.getByLabel('Session output tokens')).toHaveText('25');
    await page
      .getByRole('region', { name: 'Requests', exact: true })
      .scrollIntoViewIfNeeded();
    await page.screenshot({ path: `.test-output/sessions-${name}.png` });
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth + 1,
      ),
    );
    await navigate('Settings');
    await page
      .getByRole('button', { name: 'Delete all session data', exact: true })
      .click();
    await page.getByRole('button', { name: 'Keep it', exact: true }).click();
    await expect(page.getByLabel('Session output tokens')).toHaveText('25');
    await navigate('Settings');
    await page
      .getByRole('button', { name: 'Delete all session data', exact: true })
      .click();
    await page
      .getByRole('button', { name: 'Delete all session data', exact: true })
      .click();
    await expect(page.getByLabel('Session output tokens')).toHaveText('0');
    await expect(page.getByLabel('History session')).toContainText('Session 1');
    await expect(page.locator('.request-table tbody tr')).toHaveCount(0);
    assert.equal(fixture.traces.length, 0);
    assert.deepEqual(errors, []);
    console.log(
      `${name}: sessions, counts, in-flight switch, persistence, errors, reconnect and deletion passed`,
    );
  } finally {
    await browser.close();
  }
}

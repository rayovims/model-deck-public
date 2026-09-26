import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { createDeckFixture } from './fixtures.mjs';

const base = process.env.E2E_BASE || 'http://localhost:4310';
const browser = await chromium.launch({ headless: true, channel: 'chrome' });
try {
  for (const width of [1440, 375]) {
    const fixture = createDeckFixture();
    const { state } = fixture;
    Object.assign(state, {
      locked: true,
      lockReason:
        'Cleanup needs attention. Model changes remain locked until recovery succeeds.',
      maintenance: true,
      activeRequests: 1,
    });
    const page = await browser.newPage({ viewport: { width, height: 900 } });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await page.route('**/api/deck/**', fixture.route);
    await page.goto(base + '/?view=library');
    const banner = page.locator('.lock-banner');
    await expect(banner).toContainText('Cleanup needs attention');
    const resume = banner.getByRole('button', {
      name: 'Resume after recovery',
    });
    // The owner confirms first; nothing is sent until then.
    await resume.click();
    const dialog = page.getByRole('alertdialog');
    await expect(dialog.getByText('Resume after recovery?')).toBeVisible();
    await expect(dialog).toContainText('unloads every model on every machine');
    await dialog.getByRole('button', { name: 'Keep it locked' }).click();
    await expect(dialog).toBeHidden();
    assert.equal(fixture.recoveryResumes, 0);
    // A running request refuses recovery; the reason stays in the dialog.
    await resume.click();
    await dialog.getByRole('button', { name: 'Resume after recovery' }).click();
    await expect(dialog).toContainText(
      'Recovery waits until running requests and model operations finish.',
    );
    assert.equal(fixture.recoveryResumes, 1);
    state.activeRequests = 0;
    await dialog.getByRole('button', { name: 'Resume after recovery' }).click();
    await expect(dialog).toBeHidden();
    await expect(
      page.getByText(
        'Recovery finished. Model changes and inference are open again.',
      ),
    ).toBeVisible();
    await expect(banner).toBeHidden();
    assert.equal(fixture.recoveryResumes, 2);
    assert.equal(state.maintenance, false);
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`PASS ${width}: recovery resumes only after confirmation`);
  }
} finally {
  await browser.close();
}

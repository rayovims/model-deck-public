import { chromium, webkit, expect } from '@playwright/test';
import { createDeckFixture } from './fixtures.mjs';

const base = process.env.E2E_BASE || 'http://localhost:4310';
for (const { name, engine, options } of [
  {
    name: 'desktop',
    engine: chromium,
    options: { viewport: { width: 1440, height: 1000 } },
  },
  {
    name: 'phone',
    engine: webkit,
    options: {
      viewport: { width: 375, height: 812 },
      isMobile: true,
      hasTouch: true,
    },
  },
]) {
  const browser = await engine.launch({
    headless: true,
    ...(engine === chromium ? { channel: 'chrome' } : {}),
  });
  try {
    const page = await browser.newPage(options);
    const fixture = createDeckFixture();
    const { state, flags } = fixture;
    const first = state.models[0];
    const second = { ...first, id: 'second-model', name: 'Second model' };
    state.models.push(second);
    await page.route('**/api/deck/**', fixture.route);
    await page.goto(base + '/?view=chat');
    const picker = page.getByRole('combobox', { name: 'Chat model' });
    await expect(picker).toContainText(first.name);

    // A pending or failed load must not select a model that is not ready.
    state.loading = { model: second.id, fraction: 0.2, elapsedSeconds: 1 };
    await expect(page.locator('.load-banner')).toBeVisible();
    await expect(picker).toContainText(first.name);
    state.loading = null;
    state.operations = [
      {
        id: 'failed-load',
        kind: 'load',
        model: second.id,
        status: 'failed',
        startedAt: fixture.clock(),
        completedAt: fixture.clock(),
        error: 'Diagnostic load failed.',
      },
    ];
    await expect(page.locator('.notice')).toContainText(
      'Diagnostic load failed.',
    );
    await expect(picker).toContainText(first.name);

    state.running = [second.id];
    await expect(picker).toContainText(second.name);
    await picker.click();
    await page.getByRole('option', { name: new RegExp(first.name) }).click();
    // Observe subsequent polling without taking away an explicit selection.
    for (let poll = 0; poll < 2; poll++) {
      await page.waitForResponse((r) => r.url().endsWith('/api/deck/state'));
    }
    await expect(picker).toContainText(first.name);

    // Chat reports a lost connection once: the error strip, never a lock strip too.
    flags.offline = true;
    await expect(page.locator('.connection-error')).toContainText(
      'The machine connection ended. Retry shortly.',
    );
    await expect(page.locator('.lock-banner')).toHaveCount(0);
    await expect(picker).toContainText(first.name);
    flags.offline = false;
    await expect(page.locator('.connection-error')).toHaveCount(0);
    await expect(picker).toContainText(first.name);

    // A load completed while disconnected is selected on reconnection.
    flags.offline = true;
    await expect(page.locator('.connection-error')).toBeVisible();
    state.running = [first.id];
    await picker.click();
    await page.getByRole('option', { name: new RegExp(second.name) }).click();
    flags.offline = false;
    await expect(picker).toContainText(first.name);

    state.running = [second.id];
    await expect(picker).toContainText(second.name);
    await page.reload();
    await expect(picker).toContainText(second.name);
    console.log(
      `PASS ${name}: loaded model selection, manual choice, failure, reconnect, reload`,
    );
  } finally {
    await browser.close();
  }
}

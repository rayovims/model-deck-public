import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { createDeckFixture } from './fixtures.mjs';

const browser = await chromium.launch({ headless: true, channel: 'chrome' });
try {
  for (const width of [1440, 375]) {
    const fixture = createDeckFixture();
    const { state } = fixture;
    state.residentModels = true;
    state.models[0].ttl = 0;
    state.models.push({
      ...state.models[0],
      id: 'second-model',
      name: 'Second model',
    });
    state.running = state.models.map((model) => model.id);
    const page = await browser.newPage({ viewport: { width, height: 956 } });
    let unloaded;
    await page.route('**/api/deck/**', async (route) => {
      if (route.request().url().endsWith('/models/unload')) {
        unloaded = route.request().postDataJSON().model;
        state.running = state.running.filter((id) => id !== unloaded);
        return route.fulfill({
          contentType: 'application/json',
          body: JSON.stringify({ status: 'completed' }),
        });
      }
      return fixture.route(route);
    });
    await page.goto(
      (process.env.E2E_BASE || 'http://localhost:4310') + '/?view=discover',
    );
    await expect(page.locator('.hub-row')).toHaveCount(1);
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await expect(page.getByText(/Models stay loaded after use/)).toBeVisible();
    await expect(
      page.getByRole('button', { name: 'Unload', exact: true }),
    ).toHaveCount(2);
    await page
      .getByRole('row')
      .filter({ hasText: 'Second model' })
      .getByRole('button', { name: 'Unload', exact: true })
      .click();
    // Unload confirms first: the model is freed only after the alert dialog.
    await expect(
      page.getByRole('alertdialog').getByText('Unload Second model?'),
    ).toBeVisible();
    await expect.poll(() => unloaded).toBe(undefined);
    await page
      .getByRole('alertdialog')
      .getByRole('button', { name: 'Unload model', exact: true })
      .click();
    await expect.poll(() => unloaded).toBe('second-model');
    assert.deepEqual(state.running, ['diagnostic-model']);
    await expect(
      page.getByRole('button', { name: 'Unload', exact: true }),
    ).toHaveCount(1);
    await expect(
      page
        .getByRole('row')
        .filter({ hasText: 'Second model' })
        .getByRole('button', { name: 'Load', exact: true }),
    ).toBeVisible();
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
    );
    console.log(`PASS residency copy and targeted unload at ${width}px`);
    await page.close();
  }
} finally {
  await browser.close();
}

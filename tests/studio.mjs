import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { createDeckFixture } from './fixtures.mjs';

const base = process.env.E2E_BASE || 'http://localhost:4310';
const browser = await chromium.launch({ headless: true, channel: 'chrome' });
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
  });
  const page = await context.newPage(),
    fixture = createDeckFixture(),
    errors = [];
  fixture.enableStudio();
  const calls = [];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('**/api/deck/**', async (route) => {
    const path = new URL(route.request().url()).pathname;
    calls.push(path);
    if (path === '/api/deck/images')
      return route.fulfill({
        contentType: 'application/json',
        body: JSON.stringify({ instances: [], jobs: [] }),
      });
    return fixture.route(route);
  });
  await page.goto(base + '/?view=studio');
  await expect(
    page.getByRole('heading', { name: 'Create', exact: true }),
  ).toBeVisible();
  await expect(
    page
      .getByRole('navigation', { name: 'Destinations' })
      .getByRole('button', { name: 'Studio', exact: true }),
  ).toHaveCount(0);
  assert(!calls.some((path) => path.startsWith('/api/deck/studio/')));
  assert.deepEqual(errors, []);
  console.log(
    'PASS legacy Studio link opens Create without contacting Duet Studio',
  );
} finally {
  await browser.close();
}

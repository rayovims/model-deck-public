// All API traffic is intercepted before navigation; this never uses a fleet.
import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { createDeckFixture } from './fixtures.mjs';

const base = process.env.E2E_BASE || 'http://localhost:4310';
await mkdir('.test-output/model-deck', { recursive: true });
const browser = await chromium.launch({ channel: 'chrome' });
try {
  for (const width of [1440, 1920, 2560]) {
    const page = await browser.newPage({ viewport: { width, height: 1080 } });
    const fixture = createDeckFixture();
    fixture.profile.context = 131072;
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    for (let i = 1; i < 9; i++)
      fixture.state.models.push({
        ...fixture.profile,
        id: `fixture-model-${i}`,
        name: `Fixture model ${i}`,
        loaded: i < 3,
      });
    await page.route('**/api/deck/**', (route) => {
      const path = new URL(route.request().url()).pathname;
      const json = (value) => route.fulfill({ json: value });
      if (path === '/api/deck/images')
        return json({
          instances: [
            {
              id: 'fixture-comfy',
              machine: 'head',
              name: 'Fixture ComfyUI',
              online: true,
              running: 0,
              queued: 0,
              devices: [],
              canStart: true,
              canStop: true,
              models: [
                { id: 'fixture-sdxl', name: 'Fixture SDXL', kind: 'image' },
              ],
            },
          ],
          jobs: [],
          storage: [],
        });
      if (path === '/api/deck/orchestration')
        return json({
          projects: [
            { id: 'a'.repeat(24), name: 'Fixture project', status: 'ready' },
          ],
          tasks: [],
          conversations: [],
          defaults: {
            coordinator: fixture.profile.id,
            workers: [fixture.profile.id],
          },
          runtime: { name: 'Hermes', ready: true, detail: 'Ready' },
        });
      return fixture.route(route);
    });
    for (const view of [
      'chat',
      'library',
      'machines',
      'discover',
      'developer',
      'images',
      'tasks',
    ]) {
      await page.goto(`${base}/?view=${view}`);
      await expect(page.locator('.brand')).toContainText('Model Deck');
      await expect(page.locator('.connection-line').first()).toContainText(
        'Connected',
      );
      if (view === 'images')
        await expect(
          page.getByRole('heading', { name: 'Create an image' }),
        ).toBeVisible();
      if (view === 'library')
        await page
          .getByRole('button', { name: fixture.profile.name, exact: true })
          .click();
      if (view === 'discover') {
        await page.locator('.hub-row').first().click();
        await expect(
          page
            .getByRole('complementary', { name: 'Model files' })
            .getByRole('button', { name: 'Download', exact: true }),
        ).toBeVisible();
      }
      const layout = await page.evaluate(() => {
        const workspace = document
          .querySelector('.workspace')
          .getBoundingClientRect();
        const surface = document
          .querySelector('.view')
          .firstElementChild?.getBoundingClientRect();
        return {
          overflow: document.documentElement.scrollWidth > innerWidth,
          right: workspace.right,
          surfaceRight: surface?.right,
          background: getComputedStyle(document.body).backgroundColor,
        };
      });
      assert.equal(layout.overflow, false, `${view} overflows at ${width}`);
      assert.equal(
        layout.right,
        width,
        `${view} leaves unused workspace at ${width}`,
      );
      assert.equal(layout.background, 'rgb(14, 17, 20)');
      await page.screenshot({
        path: `.test-output/model-deck/${view}-${width}.png`,
      });
    }
    assert.deepEqual(errors, []);
    await page.close();
    console.log(`PASS desktop layouts at ${width}px`);
  }
} finally {
  await browser.close();
}

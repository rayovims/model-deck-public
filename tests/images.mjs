import { chromium, webkit, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
const video = readFileSync(
  new URL('./media/generation-fixture.mp4', import.meta.url),
);
import { createDeckFixture } from './fixtures.mjs';
const base = process.env.E2E_BASE || 'http://localhost:4310';
const pixel = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=',
  'base64',
);
for (const phone of [false, true]) {
  const browser = await (phone ? webkit : chromium).launch(
    phone ? {} : { channel: 'chrome' },
  );
  try {
    const page = await browser.newPage({
      viewport: phone
        ? { width: 390, height: 844 }
        : { width: 1440, height: 1000 },
    });
    const fixture = createDeckFixture(),
      errors = [],
      actions = [];
    fixture.enableStudio();
    let offline = false,
      mediaUnavailable = false;
    const instance = {
      id: 'fixture-comfy',
      machine: 'dual-5090',
      name: 'ComfyUI port 8188',
      online: true,
      running: 0,
      queued: 0,
      canStart: true,
      canStop: true,
      problem: null,
      checkpoints: ['fixture-sdxl.safetensors'],
      workflows: [],
      models: [
        {
          id: 'fixture-sd',
          name: 'Fixture SDXL',
          kind: 'image',
          acceptsImage: false,
        },
        {
          id: 'fixture-ltx',
          name: 'Fixture LTX 2',
          kind: 'video',
          acceptsImage: true,
        },
      ],
      devices: [
        {
          name: 'Fixture GPU',
          vram_free: 24 * 1024 ** 3,
          torch_vram_total: 8 * 1024 ** 3,
        },
      ],
    };
    const jobs = [];
    page.on('pageerror', (e) => errors.push(e.message));
    await page.route('**/api/deck/**', async (route) => {
      const path = new URL(route.request().url()).pathname.replace(
        '/api/deck/',
        '',
      );
      if (!path.startsWith('images')) return fixture.route(route);
      const json = (value, status = 200) =>
        route.fulfill({
          status,
          contentType: 'application/json',
          body: JSON.stringify(value),
        });
      if (path.includes('/files/') && mediaUnavailable)
        return json({ error: { message: 'Fixture image unavailable' } }, 503);
      if (path.includes('/files/'))
        return route.fulfill({
          contentType: path.includes('b'.repeat(24))
            ? 'video/mp4'
            : 'image/png',
          body: path.includes('b'.repeat(24)) ? video : pixel,
        });
      if (offline)
        return json(
          {
            error: {
              message: 'Fixture connection ended. Refresh to reconnect.',
            },
          },
          503,
        );
      if (path === 'images')
        return json({
          instances: [instance],
          jobs,
          storage: [
            {
              id: 'disk',
              machine: instance.machine,
              name: 'ComfyUI',
              checkedAt: Date.now() / 1000,
              groups: [{ name: 'Models', bytes: 12 * 1024 ** 3, files: 3 }],
              problem: null,
            },
          ],
        });
      const body = route.request().postDataJSON();
      actions.push({ path, body });
      if (path === 'images/jobs') {
        jobs.unshift({
          id: (jobs.length ? 'b' : 'a').repeat(24),
          instance: instance.id,
          machine: instance.machine,
          prompt: body.prompt,
          seed: body.seed ?? 42,
          workflow: 'checkpoint',
          status: 'queued',
          createdAt: Date.now() / 1000,
          error: null,
          images: [],
        });
        instance.queued = 1;
        return json(jobs[0]);
      }
      if (path.endsWith('/stop')) instance.online = false;
      if (path.endsWith('/start')) instance.online = true;
      if (path.endsWith('/free')) instance.devices[0].torch_vram_total = 0;
      return json(instance);
    });
    await page.goto(base + '/?view=images');
    await expect(
      page.getByRole('heading', { name: 'Create', exact: true }),
    ).toBeVisible();
    await expect(page.getByText('8.0 GiB', { exact: true })).toBeVisible();
    await page.screenshot({
      path: `/tmp/model-deck-create-${phone ? 'phone' : 'desktop'}-form.png`,
    });
    await page
      .getByLabel('Prompt', { exact: true })
      .fill('Fixture mountain at sunrise');
    await page.getByLabel('Seed', { exact: true }).fill('123');
    await page
      .getByRole('button', { name: 'Generate image', exact: true })
      .click();
    await expect(page.getByText('Queued on Dual 5090')).toBeVisible();
    await expect(
      page.getByRole('button', { name: 'Stop ComfyUI', exact: true }),
    ).toBeDisabled();
    assert.equal(actions[0].body.model, 'fixture-sd');
    assert.equal(actions[0].body.seed, 123);
    jobs[0].status = 'completed';
    jobs[0].images = [`images/jobs/${'a'.repeat(24)}/files/0`];
    instance.queued = 0;
    await page.getByRole('button', { name: 'Refresh instances' }).click();
    await expect(page.getByRole('img', { name: /Generated:/ })).toBeVisible();
    await expect(
      page.getByRole('img', { name: /Generated:/ }),
    ).toHaveJSProperty('naturalWidth', 1);
    mediaUnavailable = true;
    await page.reload();
    await expect(page.getByText('Completed on Dual 5090')).toBeVisible();
    const mediaError = page
      .getByRole('alert')
      .filter({ hasText: 'This media could not be loaded' });
    await expect(mediaError).toBeVisible();
    mediaUnavailable = false;
    await mediaError
      .getByRole('button', { name: 'Retry', exact: true })
      .click();
    await expect(
      page.getByRole('img', { name: /Generated:/ }),
    ).toHaveJSProperty('naturalWidth', 1);
    await page
      .getByRole('button', { name: 'Unload ComfyUI models', exact: true })
      .click();
    const dialog = page.getByRole('alertdialog');
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    assert.equal(actions.length, 1);
    await page
      .getByRole('button', { name: 'Unload ComfyUI models', exact: true })
      .click();
    await dialog
      .getByRole('button', { name: 'Unload ComfyUI models', exact: true })
      .click();
    await expect(page.getByText('0 B', { exact: true })).toBeVisible();
    await page
      .getByRole('button', { name: 'Stop ComfyUI', exact: true })
      .click();
    await dialog
      .getByRole('button', { name: 'Stop ComfyUI', exact: true })
      .click();
    await expect(page.getByText('Unreachable', { exact: true })).toBeVisible();
    await page
      .getByRole('button', { name: 'Start ComfyUI', exact: true })
      .click();
    await dialog
      .getByRole('button', { name: 'Start ComfyUI', exact: true })
      .click();
    await expect(
      page.getByText('0 running, 0 queued', { exact: true }),
    ).toBeVisible();
    offline = true;
    await page.getByRole('button', { name: 'Refresh instances' }).click();
    await expect(
      page.getByRole('alert').filter({ hasText: 'Fixture connection ended' }),
    ).toBeVisible();
    offline = false;
    await page.getByRole('button', { name: 'Refresh instances' }).click();
    await expect(
      page.getByText('Fixture connection ended. Refresh to reconnect.'),
    ).toHaveCount(0);
    await expect(
      page
        .getByRole('navigation', { name: 'Destinations' })
        .getByRole('button', { name: 'Studio', exact: true }),
    ).toHaveCount(0);
    await expect(page.getByText('12.0 GiB in 3 files')).toBeVisible();
    await page.getByRole('combobox', { name: 'Create', exact: true }).click();
    await page.getByRole('option', { name: 'Video', exact: true }).click();
    await expect(
      page.getByRole('button', { name: 'Generate video' }),
    ).toBeVisible();
    await expect(
      page.getByText('Fixture LTX 2', { exact: true }),
    ).toBeVisible();
    await page
      .getByLabel('Prompt', { exact: true })
      .fill('Fixture cup turning slowly');
    await page.locator('.images-form input[type=file]').setInputFiles({
      name: 'fixture.png',
      mimeType: 'image/png',
      buffer: pixel,
    });
    await expect(
      page.getByRole('button', { name: 'Remove starting image' }),
    ).toBeVisible();
    await page
      .getByRole('button', { name: 'Remove starting image', exact: true })
      .click();
    await expect(page.locator('.images-form input[type=file]')).toHaveValue('');
    await page.locator('.images-form input[type=file]').setInputFiles({
      name: 'fixture.png',
      mimeType: 'image/png',
      buffer: pixel,
    });
    await expect(
      page.getByRole('button', { name: 'Remove starting image', exact: true }),
    ).toBeVisible();
    await page.getByRole('button', { name: 'Generate video' }).click();
    const sent = actions.at(-1).body;
    assert.equal(sent.model, 'fixture-ltx');
    assert.equal(sent.frames, 73);
    assert.equal(sent.width, 768);
    assert.equal(sent.height, 512);
    assert(sent.image.dataUrl.startsWith('data:image/jpeg;base64,'));
    jobs[0].status = 'completed';
    jobs[0].media = [
      { kind: 'video', path: `images/jobs/${'b'.repeat(24)}/files/0` },
    ];
    await page.getByRole('button', { name: 'Refresh instances' }).click();
    await expect(page.locator('video')).toBeVisible();
    await expect
      .poll(() => page.locator('video').evaluate((v) => v.readyState))
      .toBeGreaterThanOrEqual(1);
    await page.locator('video').evaluate((v) => {
      v.muted = true;
      return v.play();
    });
    await expect
      .poll(() => page.locator('video').evaluate((v) => v.currentTime))
      .toBeGreaterThan(0);
    jobs[0].media = [];
    instance.queued = 0;
    jobs[0].status = 'failed';
    jobs[0].error = 'Fixture video failure. Try another model.';
    await page.getByRole('button', { name: 'Refresh instances' }).click();
    await expect(page.getByText(jobs[0].error)).toBeVisible();
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth + 1,
      ),
    );
    await page.screenshot({
      path: `/tmp/model-deck-images-${phone ? 'phone' : 'desktop'}.png`,
      fullPage: true,
    });
    assert.deepEqual(errors, []);
    console.log(
      `PASS Images: ${phone ? 'phone WebKit' : 'desktop Chrome'} generation, preview, reconnect, controls, memory and errors`,
    );
  } finally {
    await browser.close();
  }
}

import { chromium, webkit, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { createDeckFixture } from './fixtures.mjs';

const base = process.env.E2E_BASE || 'http://localhost:4310';
await mkdir('.test-output', { recursive: true });
for (const { name, engine, viewport } of [
  {
    name: 'desktop',
    engine: chromium,
    viewport: { width: 1440, height: 1000 },
  },
  { name: 'phone', engine: webkit, viewport: { width: 375, height: 812 } },
]) {
  const browser = await engine.launch({
    headless: true,
    ...(engine === chromium ? { channel: 'chrome' } : {}),
  });
  try {
    const page = await browser.newPage({
      viewport,
      ...(name === 'phone' ? { isMobile: true, hasTouch: true } : {}),
    });
    const fixture = createDeckFixture(),
      { state, flags, profile } = fixture;
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const pc = {
      id: 'fixture-pc',
      name: 'Fixture RTX desktop',
      label: 'Fixture PC',
      kind: 'windows-pc',
      role: 'standalone',
      online: true,
      standalone: true,
      engines: ['llama.cpp', 'ninfer'],
      gpus: [
        {
          index: 0,
          name: 'NVIDIA GeForce RTX 5090',
          memoryTotalGiB: 31.8,
          memoryUsedGiB: 2,
        },
        {
          index: 1,
          name: 'NVIDIA GeForce RTX 5090',
          memoryTotalGiB: 31.8,
          memoryUsedGiB: 0,
        },
      ],
    };
    state.machines.push(pc);
    state.disks.push({
      id: pc.id,
      name: pc.name,
      online: true,
      total: 2e12,
      free: 1e12,
      reserved: 0,
    });
    const settings = {
      device: 1,
      speculation: 'dflash2',
      draftTokens: 7,
      kvDtype: 'fp8',
      kvCapacity: 'auto',
      prefillChunk: 1024,
      hostKvMiB: 8192,
      deviceStateSlots: 1,
      hostStateSlots: 8,
      vision: true,
      preserveThinking: true,
      cudaGraphs: true,
      prefixReuse: true,
      draftHead: true,
    };
    const model = {
      ...profile,
      id: 'ninfer-model',
      name: 'Qwen3.8 NInfer',
      machine: pc.id,
      engine: 'ninfer',
      format: 'NInfer',
      managed: true,
      context: 131072,
      concurrency: 2,
      runtimeSettings: { ninfer: settings },
      capabilities: {
        ...profile.capabilities,
        contextEditable: true,
        contextMode: 'update',
        contextMax: 262144,
        parallelEditable: true,
        parallelMax: 8,
        speculationModes: ['none', 'mtp', 'dflash2'],
        vision: true,
        tools: true,
        thinking: true,
        effortLevels: ['low', 'medium', 'high', 'xhigh'],
        reasoningFormat: 'top-level',
      },
    };
    state.models.push(model);
    let fail = true,
      submitted;
    await page.route('**/api/deck/**', async (route) => {
      if (route.request().url().endsWith('/models/configure')) {
        submitted = route.request().postDataJSON();
        if (fail)
          return route.fulfill({
            status: 409,
            contentType: 'application/json',
            body: JSON.stringify({
              error: {
                message: 'The selected GPU is unavailable. Choose another GPU.',
              },
            }),
          });
        model.runtimeSettings.ninfer = submitted.ninfer;
      }
      return fixture.route(route);
    });
    await page.goto(base + '/?view=library');
    // At the desk the profile pane's Edit link is the settings control.
    if (name === 'desktop')
      await page.getByRole('button', { name: model.name, exact: true }).click();
    await page
      .getByRole('button', { name: 'Settings for ' + model.name })
      .click();
    const dialog = page.getByRole('dialog');
    await expect(
      dialog.getByRole('combobox', { name: 'NInfer GPU' }),
    ).toContainText('GPU 1');
    await expect(
      dialog.getByRole('spinbutton', { name: 'Parallel requests' }),
    ).toHaveAttribute('max', '8');
    await dialog
      .getByRole('combobox', { name: 'Speculative decoding' })
      .click();
    await page.getByRole('option', { name: 'MTP', exact: true }).click();
    await expect(
      dialog.getByRole('spinbutton', { name: 'Draft tokens' }),
    ).toHaveValue('5');
    await dialog.getByRole('combobox', { name: 'KV cache format' }).click();
    await page.getByRole('option', { name: 'NVFP4', exact: true }).click();
    await dialog
      .getByRole('button', { name: 'Apply runtime settings and reload' })
      .click();
    await expect(dialog).toContainText(
      'The selected GPU is unavailable. Choose another GPU.',
    );
    await expect(
      dialog.getByRole('combobox', { name: 'KV cache format' }),
    ).toContainText('NVFP4');
    await dialog
      .getByRole('combobox', { name: 'NInfer GPU' })
      .scrollIntoViewIfNeeded();
    await page.screenshot({ path: `.test-output/ninfer-${name}.png` });
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
    );
    fail = false;
    await dialog
      .getByRole('button', { name: 'Apply runtime settings and reload' })
      .click();
    await expect(dialog).toHaveCount(0);
    assert.equal(submitted.ninfer.speculation, 'mtp');
    assert.equal(submitted.ninfer.draftTokens, 5);
    assert.equal(submitted.ninfer.kvDtype, 'nvfp4');
    assert.equal(submitted.ninfer.device, 1);
    flags.offline = true;
    await expect(page.locator('.connection-error')).toBeVisible();
    flags.offline = false;
    await expect(page.locator('.connection-error')).toHaveCount(0);
    await page
      .getByRole('button', { name: 'Settings for ' + model.name })
      .click();
    await expect(
      page.getByRole('combobox', { name: 'KV cache format' }),
    ).toContainText('NVFP4');
    assert.deepEqual(errors, []);
    console.log(
      `PASS ${name}: NInfer controls, exact saved settings, errors, reconnect and width`,
    );
  } finally {
    await browser.close();
  }
}

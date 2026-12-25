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
      managed: true,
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
    // A loaded model's buttons are the widest ones. They stay clear of its stage.
    for (const wide of width === 1440 ? [960, 1100, 1440] : []) {
      await page.setViewportSize({ width: wide, height: 956 });
      const gap = await page
        .getByRole('row')
        .filter({ hasText: 'Second model' })
        .evaluate(
          (row) =>
            row
              .querySelector('.table-actions > :first-child')
              .getBoundingClientRect().left -
            row.querySelector('.model-track').getBoundingClientRect().right,
        );
      assert.ok(
        gap >= 8,
        `${gap} px between the stage and the buttons at ${wide} px`,
      );
    }
    // A model that passed its check may still owe its first answer. Its load
    // holds the machine until then, and an unload is the way to end it.
    const unloadOf = (name) =>
      page
        .getByRole('row')
        .filter({ hasText: name })
        .getByRole('button', { name: 'Unload', exact: true });
    const lane = { ...state.lanes[0] };
    Object.assign(state.lanes[0], {
      held: true,
      operation: 'load',
      model: 'second-model',
    });
    state.loading = {
      model: 'second-model',
      fraction: 0.99,
      elapsedSeconds: 40,
      typicalSeconds: 45,
      source: 'time',
    };
    state.runningModels = [
      { model: 'second-model', machine: 'head', state: 'starting' },
    ];
    await expect(unloadOf('Second model')).toBeDisabled();
    state.runningModels[0].state = 'ready';
    await expect(unloadOf('Second model')).toBeEnabled();
    await expect(unloadOf('Diagnostic model')).toBeDisabled();
    const strip = page.locator('.load-banner');
    await expect(strip.getByText(/elapsed, estimated 45/)).toBeVisible();
    await expect(page.getByText(/^Loading, about 99%/).first()).toBeVisible();
    // Nobody has timed this model yet, so the page makes up no figure.
    Object.assign(state.loading, { fraction: 0, typicalSeconds: 0 });
    await expect(page.getByText(/estimated|about 0%/)).toHaveCount(0);
    await expect(strip.getByText(/^40.* elapsed$/)).toBeVisible();
    if (process.env.E2E_SHOTS)
      await page.screenshot({
        path: `${process.env.E2E_SHOTS}/loading-untimed-${width}.png`,
      });
    Object.assign(state, { loading: null, runningModels: [] });
    state.lanes[0] = lane;
    await expect(unloadOf('Diagnostic model')).toBeEnabled();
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
    // A changed profile restarts its machine's runtime: the loaded neighbour is
    // named before anything is sent, and the request says it may go.
    const other = state.models.at(-1);
    Object.assign(other, {
      id: 'deck-' + 'e'.repeat(16),
      managed: true,
      capabilities: { ...other.capabilities, contextMode: 'update' },
    });
    state.models[0].typicalLoadSeconds = 462;
    const sent = [];
    page.on('request', (request) => {
      if (/models\/(configure|remove-profile)$/.test(request.url()))
        sent.push(request.postDataJSON());
    });
    const stops =
      'Spark pair restarts its model runtime for this change, which unloads Diagnostic model. Loading it again takes about 7m 42s.';
    await page.reload();
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    const pick = async (label) => {
      if (width > 1200)
        await page
          .getByRole('button', { name: other.name, exact: true })
          .click();
      await page.getByRole('button', { name: label, exact: true }).click();
    };
    await pick('Remove profile ' + other.name);
    const removal = page.getByRole('alertdialog');
    await expect(removal.getByText(stops)).toBeVisible();
    await removal.getByRole('button', { name: 'Keep profile' }).click();
    assert.deepEqual(sent, []);
    if (width > 1200)
      await page.getByRole('button', { name: other.name, exact: true }).click();
    await pick('Settings for ' + other.name);
    const settings = page.getByRole('dialog');
    await expect(settings.getByText(stops)).toHaveCount(0);
    await settings.getByLabel('Model context window').fill('4096');
    await expect(settings.getByText(stops)).toBeVisible();
    const apply = settings.getByRole('button', {
      name: 'Unload 1 model, apply and reload',
    });
    await apply.scrollIntoViewIfNeeded();
    if (process.env.E2E_SHOTS)
      await page.screenshot({
        path: `${process.env.E2E_SHOTS}/profile-change-${width}.png`,
      });
    await apply.click();
    await expect.poll(() => sent.length).toBe(1);
    assert.deepEqual(
      [sent[0].model, sent[0].context, sent[0].unloads],
      [other.id, 4096, ['diagnostic-model']],
    );
    // With only its own model loaded, a changed profile asks nothing.
    state.running = [other.id];
    await page.reload();
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await pick('Remove profile ' + other.name);
    await expect(removal.getByText(/restarts its model runtime/)).toHaveCount(
      0,
    );
    await removal
      .getByRole('button', { name: 'Remove profile', exact: true })
      .click();
    await expect.poll(() => sent.length).toBe(2);
    assert.deepEqual(sent[1], { model: other.id });
    console.log(`PASS residency copy and targeted unload at ${width}px`);
    await page.close();
  }
} finally {
  await browser.close();
}

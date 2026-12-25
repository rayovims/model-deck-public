import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { createDeckFixture } from './fixtures.mjs';

const browser = await chromium.launch({ headless: true, channel: 'chrome' });
try {
  for (const width of [1440, 375]) {
    const fixture = createDeckFixture();
    const { state } = fixture;
    state.residentModels = true;
    state.models.push(
      { ...state.models[0], id: 'resident-a', name: 'Resident A' },
      { ...state.models[0], id: 'resident-b', name: 'Resident B', nodes: 2 },
    );
    state.running = ['resident-a', 'resident-b'];
    const page = await browser.newPage({ viewport: { width, height: 956 } });
    let shortage = true,
      stale = false,
      disconnected = false;
    const accepted = [];
    const plan = {
      token: 'c'.repeat(48),
      model: 'diagnostic-model',
      name: 'Diagnostic model',
      requiredGiB: 90,
      machines: [
        { name: 'Spark 1', availableGiB: 60, neededGiB: 30 },
        { name: 'Spark 2', availableGiB: 80, neededGiB: 10 },
      ],
      models: [
        { id: 'resident-a', name: 'Resident A', nodes: 1, estimatedGiB: 20 },
        { id: 'resident-b', name: 'Resident B', nodes: 2, estimatedGiB: 40 },
      ],
    };
    await page.route('**/api/deck/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (
        route.request().method() === 'POST' &&
        (path.endsWith('/models/load') || path.endsWith('/messages'))
      ) {
        const body = route.request().postDataJSON();
        if (disconnected)
          return route.fulfill({
            status: 503,
            contentType: 'application/json',
            body: JSON.stringify({
              error: {
                message: 'The machine connection ended. Retry shortly.',
              },
            }),
          });
        if (shortage && (!body.unloadChoice || stale)) {
          stale = false;
          return route.fulfill({
            status: 409,
            contentType: 'application/json',
            body: JSON.stringify({
              error: {
                message: 'Choose loaded models to unload.',
                code: 'unload_required',
                memoryChoice: plan,
              },
            }),
          });
        }
        accepted.push(body);
        state.running = state.running.filter(
          (m) => !body.unloadChoice?.models.includes(m),
        );
        if (!state.running.includes(body.model)) state.running.push(body.model);
        if (path.endsWith('/models/load'))
          return route.fulfill({
            contentType: 'application/json',
            body: JSON.stringify({ status: 'running' }),
          });
      }
      return fixture.route(route);
    });
    const nav = async (name) => {
      await page.getByRole('button', { name, exact: true }).click();
    };
    await page.goto(
      (process.env.E2E_BASE || 'http://localhost:4310') + '/?view=discover',
    );
    await expect(page.locator('.hub-row')).toHaveCount(1);
    await nav('Library');
    const row = page.getByRole('row').filter({ hasText: 'Diagnostic model' });
    await row.getByRole('button', { name: 'Load', exact: true }).click();
    const dialog = page
      .getByRole('dialog')
      .filter({ hasText: 'Choose models to unload' });
    const confirm = dialog.getByRole('button', {
      name: 'Unload selected and continue',
    });
    await expect(dialog).toBeVisible();
    await expect(confirm).toBeDisabled();
    await expect(dialog.getByRole('checkbox')).toHaveCount(2);
    assert.equal(accepted.length, 0);
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(dialog).not.toBeVisible();
    assert.deepEqual(state.running, ['resident-a', 'resident-b']);
    // A newer guard names the fewest models that make room. The owner still picks.
    const [older, newer] = [
      structuredClone(plan),
      {
        suggested: ['resident-b'],
        models: plan.models.map((m) => ({
          ...m,
          machines: m.nodes > 1 ? ['Spark 1', 'Spark 2'] : ['Spark 1'],
          active: m.nodes > 1 ? 2 : 0,
        })),
      },
    ];
    Object.assign(plan, newer);
    await row.getByRole('button', { name: 'Load', exact: true }).click();
    await expect(dialog).toContainText(
      'Diagnostic model needs more memory. Unloading Resident B would make enough room.',
    );
    for (const name of ['Unload Resident A', 'Unload Resident B'])
      await expect(dialog.getByRole('checkbox', { name })).not.toBeChecked();
    await expect(dialog.locator('.memory-models')).toContainText(
      'Spark pair, about 40.0 GiB per machine, answering 2 requests',
    );
    await expect(dialog).toContainText(
      'A model that is answering can be unloaded once it has finished.',
    );
    await expect(confirm).toBeDisabled();
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    plan.suggested = [];
    await row.getByRole('button', { name: 'Load', exact: true }).click();
    await expect(dialog).toContainText(
      'unloading all of them may not be enough',
    );
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    assert.equal(accepted.length, 0);
    delete plan.suggested;
    Object.assign(plan, older);
    await row.getByRole('button', { name: 'Load', exact: true }).click();
    await dialog.getByRole('checkbox', { name: 'Unload Resident B' }).check();
    stale = true;
    await confirm.click();
    await expect(
      dialog.getByRole('checkbox', { name: 'Unload Resident B' }),
    ).not.toBeChecked();
    assert.equal(accepted.length, 0);
    await dialog.getByRole('checkbox', { name: 'Unload Resident B' }).check();
    await confirm.click();
    await expect.poll(() => accepted.length).toBe(1);
    assert.deepEqual(accepted[0].unloadChoice.models, ['resident-b']);
    assert.deepEqual(state.running, ['resident-a', 'diagnostic-model']);
    await expect(dialog).not.toBeVisible();
    // Chat has the same confirmation flow; cancelling retains its unsent draft.
    await row
      .getByRole('button', { name: 'Chat with Diagnostic model', exact: true })
      .click();
    const prompt = page.getByRole('textbox', { name: 'Message your model' });
    await prompt.fill('Memory picker diagnostic draft');
    await page
      .getByRole('button', { name: 'Send message', exact: true })
      .click();
    await expect(dialog).toBeVisible();
    await dialog.getByRole('button', { name: 'Cancel', exact: true }).click();
    await expect(prompt).toHaveValue('Memory picker diagnostic draft');
    assert.equal(accepted.length, 1);
    await page
      .getByRole('button', { name: 'Send message', exact: true })
      .click();
    await dialog.getByRole('checkbox', { name: 'Unload Resident A' }).check();
    disconnected = true;
    await confirm.click();
    await expect(
      page.getByText('The machine connection ended. Retry shortly.', {
        exact: true,
      }),
    ).toBeVisible();
    await expect(prompt).toHaveValue('Memory picker diagnostic draft');
    disconnected = false;
    shortage = false;
    await page
      .getByRole('button', { name: 'Send message', exact: true })
      .click();
    await expect.poll(() => accepted.length).toBe(2);
    assert.equal(accepted[1].content, 'Memory picker diagnostic draft');
    assert.equal(accepted[1].unloadChoice, undefined);
    await expect(dialog).not.toBeVisible();
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
    );
    console.log(
      `PASS memory choice, cancel, stale selection, chat draft, reconnect at ${width}px`,
    );
    await page.close();
  }
} finally {
  await browser.close();
}

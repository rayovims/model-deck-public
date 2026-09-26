import { chromium, webkit, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { createDeckFixture } from './fixtures.mjs';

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
    const fixture = createDeckFixture();
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const model = fixture.profile;
    model.context = 131072;
    fixture.state.models.push(
      ...['worker-one', 'worker-two'].map((id, index) => ({
        ...model,
        id,
        name: 'Coding worker ' + (index + 1),
      })),
    );
    const project = {
      id: 'a'.repeat(24),
      name: 'Diagnostic project',
      source: 'Fixture',
      status: 'ready',
      testCommand: 'python3 -m unittest',
    };
    const tasks = [];
    let offline = false;
    const actions = [];
    await page.route('**/api/deck/**', async (route) => {
      const path = new URL(route.request().url()).pathname.replace(
        '/api/deck/',
        '',
      );
      if (!path.startsWith('orchestration')) return fixture.route(route);
      const reply = (data, status = 200) =>
        route.fulfill({
          status,
          contentType: 'application/json',
          body: JSON.stringify(data),
        });
      if (offline)
        return reply(
          { error: { message: 'Task connection unavailable. Retry shortly.' } },
          503,
        );
      if (route.request().method() === 'POST') {
        const data = route.request().postDataJSON();
        actions.push({ path, data });
        if (path === 'orchestration/tasks') {
          tasks.push({
            ...data,
            title: 'Add two utilities',
            status: 'running',
            phase: 'implementing',
            createdAt: Date.now() / 1000,
            updatedAt: Date.now() / 1000,
            steps: [
              {
                id: 'format',
                title: 'Implement formatting',
                goal: 'Format values',
                dependsOn: [],
                status: 'running',
                model: 'worker-one',
              },
            ],
          });
          return reply({ id: data.id });
        }
        if (path.endsWith('/stop')) tasks[0].status = 'cancelled';
        if (path.endsWith('/retry')) return reply({ id: tasks[0].id });
        return reply({ id: tasks[0]?.id || project.id });
      }
      if (path === 'orchestration')
        return reply({
          projects: [project],
          tasks,
          defaults: {
            coordinator: model.id,
            workers: ['worker-one', 'worker-two'],
          },
          runtime: { name: 'Hermes', ready: true, detail: 'Ready' },
        });
      return reply({
        task: tasks[0],
        events: [
          {
            id: 1,
            at: Date.now() / 1000,
            kind: 'tool',
            step: 'format',
            message: 'Reading utility source',
          },
        ],
        diff:
          tasks[0]?.status === 'completed'
            ? 'diff --git a/utils.py b/utils.py\n+value = 1\n'
            : '',
      });
    });
    await page.goto('http://localhost:4310/?view=tasks');
    await expect(
      page.getByRole('heading', { name: 'New coding task' }),
    ).toBeVisible();
    await page
      .getByRole('textbox', { name: 'What should the team build or fix?' })
      .fill('Add two utilities and verify both with tests.');
    await page
      .getByRole('checkbox', { name: 'Wake sleeping computers if needed' })
      .check();
    await page.getByRole('button', { name: 'Start coding task' }).click();
    assert.equal(
      actions.find((action) => action.path === 'orchestration/tasks').data
        .wakeSleeping,
      true,
    );
    await expect(
      page.getByRole('heading', { name: 'Add two utilities' }),
    ).toBeVisible();
    await page
      .getByRole('textbox', { name: 'Guidance for the team' })
      .fill('Keep existing exports compatible.');
    await page.getByRole('button', { name: 'Send guidance' }).click();
    await expect
      .poll(() => actions.some((row) => row.path.endsWith('/guidance')))
      .toBe(true);
    offline = true;
    await expect(
      page.getByText('Task connection unavailable. Retry shortly.').first(),
    ).toBeVisible();
    offline = false;
    await expect(
      page.getByText('Task connection unavailable. Retry shortly.'),
    ).toHaveCount(0);
    await page.getByRole('button', { name: 'Stop task' }).click();
    await expect(
      page.getByRole('button', { name: 'Retry task' }),
    ).toBeVisible();
    tasks[0].status = 'completed';
    tasks[0].steps[0].status = 'completed';
    tasks[0].test = {
      command: project.testCommand,
      exitCode: 0,
      output: '2 tests passed',
    };
    tasks[0].review = {
      approved: true,
      summary: 'Both utilities satisfy their requirements.',
    };
    await expect(
      page.getByText('Both utilities satisfy their requirements.'),
    ).toBeVisible();
    await page.getByText('Review changes', { exact: true }).click();
    await expect(
      page.getByRole('button', { name: 'Download patch' }),
    ).toBeVisible();
    assert.ok(
      (await page.evaluate(() => document.documentElement.scrollWidth)) <=
        viewport.width + 1,
    );
    await page.screenshot({
      path: `.test-output/tasks-${name}.png`,
      fullPage: true,
    });
    assert.deepEqual(errors, []);
    console.log(
      `PASS ${name}: start, workers, guidance, reconnect, stop, review and patch`,
    );
  } finally {
    await browser.close();
  }
}

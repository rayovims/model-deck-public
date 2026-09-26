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
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const fixture = createDeckFixture();
    fixture.profile.context = 131072;
    const sleepingModel = {
      ...fixture.profile,
      machine: 'sleeping-pc',
      status: 'offline',
    };
    fixture.state.models = fixture.state.models.filter(
      (m) => m.id !== sleepingModel.id,
    );
    fixture.state.machines.push({
      id: 'sleeping-pc',
      name: 'Sleeping workstation',
      label: 'Sleeping workstation',
      kind: 'windows-pc',
      online: false,
      power: { control: true, state: 'asleep', since: 1 },
    });
    const computer = {
      machine: 'head',
      hostname: 'fixture-spark',
      user: 'fixture-owner',
      platform: 'Linux',
      architecture: 'aarch64',
      home: '/home/fixture-owner',
      access: 'owner account',
      enabled: true,
    };
    const projects = [
      {
        id: 'c'.repeat(24),
        name: 'Existing coding project',
        status: 'ready',
        source: 'fixture',
        testCommand: 'python -m unittest',
      },
    ];
    const tasks = [];
    const sends = [];
    let offline = false,
      rejectProject = true;
    await page.route('**/api/deck/**', async (route) => {
      const path = new URL(route.request().url()).pathname.replace(
        '/api/deck/',
        '',
      );
      if (!path.startsWith('orchestration')) return fixture.route(route);
      const reply = (value, status = 200) =>
        route.fulfill({
          status,
          contentType: 'application/json',
          body: JSON.stringify(value),
        });
      if (offline)
        return reply(
          {
            error: {
              message: 'Assistant connection unavailable. Retry shortly.',
            },
          },
          503,
        );
      if (route.request().method() === 'POST') {
        const data = route.request().postDataJSON();
        if (path === 'orchestration/projects') {
          if (rejectProject) {
            rejectProject = false;
            return reply(
              { error: { message: 'Project creation failed. Try again.' } },
              503,
            );
          }
          assert.equal(data.kind, 'assistant');
          projects.push({
            id: 'a'.repeat(24),
            kind: 'assistant',
            name: data.name,
            status: 'ready',
            source: 'local assistant',
            testCommand: '',
            computer,
          });
          return reply(projects.at(-1));
        }
        if (path === 'orchestration/tasks') {
          sends.push(data);
          if (!data.conversationId)
            tasks.push({
              ...data,
              kind: 'assistant',
              title: data.prompt,
              status: 'running',
              phase: 'responding',
              preparation: data.wakeSleeping
                ? 'Waking the selected computer…'
                : '',
              computer,
              steps: [],
              messages: [],
            });
          const task = tasks[0];
          task.status = 'running';
          task.messages.push(
            {
              id: data.id,
              role: 'user',
              content: data.prompt,
              status: 'completed',
            },
            {
              id: String(sends.length),
              role: 'assistant',
              content: 'Checking the computer…',
              status: 'running',
            },
          );
          return reply({ id: task.id });
        }
        if (path.endsWith('/stop')) {
          tasks[0].status = 'cancelled';
          tasks[0].messages.at(-1).status = 'cancelled';
          return reply({ id: tasks[0].id });
        }
      }
      if (path === 'orchestration')
        return reply({
          projects,
          tasks,
          sleepingModels: [sleepingModel],
          runtime: { name: 'Hermes', ready: true, detail: 'Ready', computer },
          defaults: {
            coordinator: fixture.profile.id,
            workers: [],
            project: projects.find((project) => project.kind === 'assistant')
              ?.id,
          },
        });
      return reply({
        task: tasks[0],
        diff: '',
        events: [
          { id: 1, kind: 'command', message: 'hostname', at: 1, step: '1' },
          {
            id: 2,
            kind: 'command-result',
            message: 'Exit code: 0\nfixture-spark',
            at: 2,
            step: '1',
          },
        ],
      });
    });
    await page.goto('http://localhost:4310/?view=tasks');
    await page
      .getByRole('button', { name: 'Add project', exact: true })
      .first()
      .click();
    await page
      .getByRole('textbox', { name: 'Project name', exact: true })
      .fill('General assistant');
    await expect(
      page.getByRole('textbox', { name: 'Repository URL' }),
    ).toHaveCount(0);
    await page
      .getByRole('button', { name: 'Create assistant project' })
      .click();
    await expect(
      page.getByRole('dialog').getByText('Project creation failed. Try again.'),
    ).toBeVisible();
    await page
      .getByRole('button', { name: 'Create assistant project' })
      .click();
    await expect(
      page.getByRole('heading', { name: 'New assistant conversation' }),
    ).toBeVisible();
    await expect(
      page.getByRole('group', { name: 'Coding workers' }),
    ).toHaveCount(0);
    await expect(
      page.getByText(/Sleeping workstation is asleep or waking/),
    ).toBeVisible();
    await page
      .getByRole('textbox', { name: 'What would you like help with?' })
      .fill('Hi');
    const wake = page.getByRole('checkbox', {
      name: 'Wake sleeping computers if needed',
    });
    await expect(wake).not.toBeChecked();
    await wake.check();
    await page.getByRole('button', { name: 'Start conversation' }).click();
    await expect(page.getByRole('status')).toHaveText(
      'Waking the selected computer…',
    );
    await expect(page.getByText('Checking the computer…')).toBeVisible();
    assert.deepEqual(sends[0].workers, []);
    assert.equal(sends[0].wakeSleeping, true);
    tasks[0].preparation = '';
    tasks[0].status = 'completed';
    tasks[0].messages.at(-1).content =
      'I am on fixture-spark under fixture-owner.';
    tasks[0].messages.at(-1).status = 'completed';
    await expect(
      page.getByText('I am on fixture-spark under fixture-owner.'),
    ).toBeVisible();
    const composer = page.getByRole('textbox', {
      name: 'Message your assistant',
    });
    await composer.fill('What operating system is that?');
    offline = true;
    await page
      .getByRole('button', { name: 'Send message', exact: true })
      .click();
    await expect(
      page
        .getByText('Assistant connection unavailable. Retry shortly.')
        .first(),
    ).toBeVisible();
    await expect(composer).toHaveValue('What operating system is that?');
    offline = false;
    await expect(
      page.getByRole('button', { name: 'Send message', exact: true }),
    ).toBeEnabled({ timeout: 10000 });
    await page
      .getByRole('button', { name: 'Send message', exact: true })
      .click();
    await expect(
      page.getByRole('button', { name: 'Stop reply' }),
    ).toBeVisible();
    assert.equal(sends[1].conversationId, tasks[0].id);
    assert.equal(sends[1].wakeSleeping, true);
    await page.getByRole('button', { name: 'Stop reply' }).click();
    await expect(page.getByRole('button', { name: 'Stop reply' })).toHaveCount(
      0,
    );
    await page.reload();
    await expect(
      page.getByRole('heading', { name: 'New assistant conversation' }),
    ).toBeVisible();
    await page.getByRole('button', { name: 'Hi Stopped', exact: true }).click();
    await expect(
      page.getByRole('checkbox', { name: 'Wake sleeping computers if needed' }),
    ).toBeChecked();
    await expect(
      page.getByText('What operating system is that?', { exact: true }),
    ).toBeVisible();
    await page.getByText('Commands and results (1)', { exact: true }).click();
    await expect(
      page.locator('pre').filter({ hasText: 'Exit code: 0' }),
    ).toBeVisible();
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
    );
    await page.screenshot({ path: `.test-output/assistant-${name}.png` });
    assert.deepEqual(errors, []);
    console.log(
      `PASS ${name}: general project, short prompt, streamed reply, follow-up, commands, stop, errors and reload`,
    );
  } finally {
    await browser.close();
  }
}

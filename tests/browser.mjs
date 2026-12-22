import { createDeckFixture } from './fixtures.mjs';
import { chromium, expect } from '@playwright/test';
import { mkdir } from 'node:fs/promises';
import assert from 'node:assert/strict';
const base = process.env.E2E_BASE || 'http://localhost:4310';
const browser = await chromium.launch({ headless: true, channel: 'chrome' });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
await mkdir('.test-output', { recursive: true });
const errors = [];
page.on('pageerror', (error) => errors.push(error.message));
const fixture = createDeckFixture();
const { state, artifact, chats, done } = fixture;
await page.route('**/api/deck/**', fixture.route);

let checks = 0;
async function check(name, fn) {
  await fn();
  checks++;
  console.log('PASS ' + name);
}
try {
  await page.goto(base + '/?view=discover');
  await expect(page.locator('.hub-row')).toHaveCount(1);
  await check('discovery, empty results, format preserves query', async () => {
    await page
      .getByRole('textbox', { name: 'Search Hugging Face' })
      .fill('no-results');
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await expect(
      page.getByRole('heading', { name: 'No models found' }),
    ).toBeVisible();
    await page
      .getByRole('textbox', { name: 'Search Hugging Face' })
      .fill('Diagnostic');
    await page.getByRole('button', { name: 'Search', exact: true }).click();
    await expect(page.locator('.hub-row')).toHaveCount(1);
    await page
      .getByRole('radiogroup', { name: 'Model format' })
      .getByRole('radio', { name: 'All', exact: true })
      .click();
    await expect.poll(() => fixture.lastSearch).toBe('Diagnostic');
  });
  await check(
    'inspect pinned files and download with pause/resume/cancel',
    async () => {
      await page.locator('.hub-row').click();
      const pane = page.getByRole('complementary', { name: 'Model files' });
      await expect(pane.getByText('Revision', { exact: true })).toBeVisible();
      await expect(pane).toContainText('22.9 MiB in 1 file to Spark 1.');
      await pane.getByRole('button', { name: 'Download', exact: true }).click();
      await expect(
        page.getByRole('dialog', { name: 'Downloads' }),
      ).toBeVisible();
      await page.getByRole('button', { name: 'Pause', exact: true }).click();
      await expect(page.getByText('Paused', { exact: true })).toBeVisible();
      await page.getByRole('button', { name: 'Resume', exact: true }).click();
      await expect(
        page.getByRole('button', { name: 'Pause', exact: true }),
      ).toBeVisible();
      await page.getByRole('button', { name: 'Cancel', exact: true }).click();
      await expect.poll(() => state.downloads[0].status).toBe('cancelled');
      await page.keyboard.press('Escape');
    },
  );
  await check(
    'verified downloads create personal runtime profiles',
    async () => {
      state.downloads[0].status = 'completed';
      state.downloads[0].bytes = 24000000;
      state.artifacts = [artifact()];
      await page.getByRole('button', { name: 'Library', exact: true }).click();
      await page.getByRole('tab', { name: /Downloaded files/ }).click();
      await expect(
        page.getByRole('button', { name: 'Create profile', exact: true }),
      ).toBeVisible();
      await page
        .getByRole('button', { name: 'Create profile', exact: true })
        .click();
      await page
        .getByRole('textbox', { name: 'Profile name' })
        .fill('Test CPU profile');
      await page.getByRole('checkbox', { name: 'CPU diagnostic mode' }).check();
      await page
        .getByRole('button', { name: 'Create profile', exact: true })
        .click();
      await page.getByRole('tab', { name: /Runtime profiles/ }).click();
      await expect(
        page.getByText('Test CPU profile', { exact: true }),
      ).toBeVisible();
    },
  );
  await check(
    'maximum settings come from the machines and fill the profile form',
    async () => {
      await page.getByRole('tab', { name: /Downloaded files/ }).click();
      await page
        .getByRole('button', { name: 'Create profile', exact: true })
        .click();
      await page
        .getByRole('button', { name: 'Compute maximum settings' })
        .click();
      await expect(
        page.getByRole('spinbutton', { name: 'Context tokens' }),
      ).toHaveValue('32768');
      await expect(
        page.getByRole('spinbutton', { name: 'Images in one prompt' }),
      ).toHaveValue('64');
      await expect(page.getByText('32.8K token context')).toBeVisible();
      await expect(page.getByText('Run:ai streaming loader')).toBeVisible();
      await expect(
        page.getByText('42.1 GiB of weights in a 87.1 GiB runtime budget'),
      ).toBeVisible();
      await expect(page.getByText(/Still checking them/)).toBeVisible();
      // The review outlives the proxy deadline and is collected by a later call.
      await expect(
        page.getByText(
          'Raised the image limit for a vision model that reads page scans.',
        ),
      ).toBeVisible({ timeout: 15000 });
      await expect(
        page.getByRole('spinbutton', { name: 'Images in one prompt' }),
      ).toHaveValue('16');
      await page.keyboard.press('Escape');
      await page.getByRole('tab', { name: /Runtime profiles/ }).click();
    },
  );
  await check(
    'model defaults, reasoning, and stable context edit',
    async () => {
      // At the desk a profile opens in the pane beside the list, whose Edit
      // link is the settings control.
      await page
        .getByRole('button', { name: 'Test CPU profile', exact: true })
        .click();
      const pane = page.getByRole('complementary', { name: 'Profile' });
      await expect(pane).toContainText('On disk, runs on Spark 1');
      await expect(pane).toContainText('Sampling defaults');
      await pane
        .getByRole('button', {
          name: 'Settings for Test CPU profile',
          exact: true,
        })
        .click();
      await page
        .getByRole('spinbutton', { name: 'Default temperature' })
        .fill('0.3');
      await page.getByRole('spinbutton', { name: 'Default top P' }).fill('0.9');
      await page.getByRole('spinbutton', { name: 'Default seed' }).fill('42');
      await page.getByRole('combobox', { name: 'Reasoning effort' }).click();
      await page.getByRole('option', { name: 'High', exact: true }).click();
      await page
        .getByRole('combobox', { name: 'Thinking', exact: true })
        .click();
      await page.getByRole('option', { name: 'Off', exact: true }).click();
      await page.getByRole('button', { name: 'Save model defaults' }).click();
      const target = state.models.find((m) => m.name === 'Test CPU profile');
      assert.equal(target.defaults.reasoning_effort, 'high');
      assert.equal(target.defaults.thinking, false);
      assert.equal(target.defaults.seed, 42);
      await expect(pane).toContainText('0.3');
      await pane
        .getByRole('button', {
          name: 'Settings for Test CPU profile',
          exact: true,
        })
        .click();
      await expect(
        page.getByRole('spinbutton', { name: 'Default temperature' }),
      ).toHaveValue('0.3');
      await page
        .getByRole('spinbutton', { name: 'Model context window' })
        .fill('4096');
      await page
        .getByRole('button', { name: 'Apply runtime settings and reload' })
        .click();
      assert.equal(target.context, 4096);
      assert.equal(target.id, 'deck-' + 'd'.repeat(16));
    },
  );
  await check('load and unload controls', async () => {
    const row = page.getByRole('row').filter({ hasText: 'Test CPU profile' });
    await row.getByRole('button', { name: 'Load', exact: true }).click();
    await expect(
      row.getByRole('button', { name: 'Unload', exact: true }),
    ).toBeVisible();
    await page.getByRole('button', { name: 'Chat', exact: true }).click();
    await expect(
      page.getByRole('combobox', { name: 'Chat model', exact: true }),
    ).toContainText('Test CPU profile');
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await row.getByRole('button', { name: 'Unload', exact: true }).click();
    const unloadConfirm = page.getByRole('alertdialog');
    await expect(unloadConfirm).toContainText('Test CPU profile');
    await expect(
      unloadConfirm.getByRole('button', { name: 'Keep it loaded' }),
    ).toBeVisible();
    await unloadConfirm
      .getByRole('button', { name: 'Unload model', exact: true })
      .click();
    await expect(
      row.getByRole('button', { name: 'Load', exact: true }),
    ).toBeVisible();
  });
  await check('chat admission, progress, stop and saved history', async () => {
    await page
      .getByRole('button', { name: 'Chat with Diagnostic model', exact: true })
      .click();
    await page
      .getByRole('textbox', { name: 'Message your model' })
      .fill('Diagnostic request');
    await page.getByRole('button', { name: 'Send message' }).click();
    await expect(
      page.getByRole('button', { name: 'Stop', exact: true }),
    ).toBeVisible();
    await expect(page.locator('.progress-summary')).toContainText('Prompt 50%');
    await page.getByRole('button', { name: 'Stop', exact: true }).click();
    await expect(page.locator('.message-assistant')).toContainText('Stopped');
    const activeId = page.url().split('chat=')[1];
    assert.ok(activeId);
    await page.reload();
    await expect(page.locator('.message-user')).toHaveText(
      /Diagnostic request/,
    );
    assert.equal(chats.size, 1);
  });
  await check(
    'retry replaces exchange and completed answer shows metrics',
    async () => {
      await page.getByRole('button', { name: 'Retry', exact: true }).click();
      await expect(
        page.getByRole('button', { name: 'Stop', exact: true }),
      ).toBeVisible();
      const chat = [...chats.values()][0];
      assert.equal(chat.messages.length, 2);
      done(chat);
      await expect(page.locator('.message-assistant')).toContainText(
        'Diagnostic complete.',
      );
      await expect(page.locator('.message-footer')).toContainText([
        '',
        '18 tokens',
      ]);
    },
  );
  await check('queued messages send one per completed reply', async () => {
    const composer = page.getByRole('textbox', { name: 'Message your model' });
    await composer.fill('Second question');
    await page.getByRole('button', { name: 'Send message' }).click();
    await expect(
      page.getByRole('button', { name: 'Stop', exact: true }),
    ).toBeVisible();
    await composer.fill('Queued follow-up');
    await composer.press('Enter');
    await composer.fill('Second follow-up');
    await page.getByRole('button', { name: 'Queue message' }).click();
    await expect(page.locator('.queued-message')).toHaveText([
      /Queued follow-up/,
      /Second follow-up/,
    ]);
    await expect(composer).toHaveValue('');
    const chat = [...chats.values()][0];
    assert.equal(chat.messages.length, 4);
    done(chat);
    await expect(page.locator('.message-user').last()).toHaveText(
      /Queued follow-up/,
    );
    await expect(page.locator('.queued-message')).toHaveText([
      /Second follow-up/,
    ]);
    await expect(
      page.getByRole('button', { name: 'Stop', exact: true }),
    ).toBeVisible();
    assert.equal(chat.messages.length, 6);
    assert.equal(chat.messages[4].content, 'Queued follow-up');
    done(chat);
    await expect(page.locator('.message-user').last()).toHaveText(
      /Second follow-up/,
    );
    await expect(page.locator('.queued-message')).toHaveCount(0);
    assert.equal(chat.messages.length, 8);
    assert.equal(chat.model, 'diagnostic-model');
  });
  await check('a stopped reply holds the queue until it is sent', async () => {
    const composer = page.getByRole('textbox', { name: 'Message your model' });
    await composer.fill('Held follow-up');
    await page.getByRole('button', { name: 'Queue message' }).click();
    await expect(page.locator('.queued-message')).toHaveText(/Held follow-up/);
    await page.getByRole('button', { name: 'Stop', exact: true }).click();
    await expect(page.locator('.message-assistant').last()).toContainText(
      'Stopped',
    );
    await expect(page.locator('.queued-messages')).toContainText('Held.');
    const chat = [...chats.values()][0];
    assert.equal(chat.messages.length, 8);
    await page.getByRole('button', { name: 'Send queued message' }).click();
    await expect(page.locator('.message-user').last()).toHaveText(
      /Held follow-up/,
    );
    await expect(page.locator('.queued-message')).toHaveCount(0);
    assert.equal(chat.messages.length, 10);
    done(chat);
    await expect(
      page.getByRole('button', { name: 'Send message' }),
    ).toBeVisible();
  });
  await check('a new message resumes a held queue', async () => {
    const composer = page.getByRole('textbox', { name: 'Message your model' });
    await composer.fill('Third question');
    await page.getByRole('button', { name: 'Send message' }).click();
    await expect(
      page.getByRole('button', { name: 'Stop', exact: true }),
    ).toBeVisible();
    await composer.fill('Resumed follow-up');
    await page.getByRole('button', { name: 'Queue message' }).click();
    await page.getByRole('button', { name: 'Stop', exact: true }).click();
    await expect(page.locator('.queued-messages')).toContainText('Held.');
    await composer.fill('Correction');
    await page.getByRole('button', { name: 'Send message' }).click();
    await expect(
      page.getByRole('button', { name: 'Stop', exact: true }),
    ).toBeVisible();
    await expect(page.locator('.queued-message')).toHaveText(
      /Resumed follow-up/,
    );
    const chat = [...chats.values()][0];
    assert.equal(chat.messages.length, 14);
    done(chat);
    await expect(page.locator('.message-user').last()).toHaveText(
      /Resumed follow-up/,
    );
    await expect(page.locator('.queued-message')).toHaveCount(0);
    assert.equal(chat.messages.length, 16);
    done(chat);
    await expect(
      page.getByRole('button', { name: 'Send message' }),
    ).toBeVisible();
  });
  await check('chat settings survive reload', async () => {
    await page.getByRole('button', { name: 'Chat settings' }).click();
    await page
      .getByRole('textbox', { name: 'System prompt' })
      .fill('Persistent system instructions');
    await page.getByRole('combobox', { name: 'Reasoning effort' }).click();
    await page.getByRole('option', { name: 'Medium', exact: true }).click();
    await page
      .getByRole('spinbutton', { name: 'Top P', exact: true })
      .fill('0.85');
    await page.getByRole('button', { name: 'Save settings' }).click();
    await page.reload();
    await page.getByRole('button', { name: 'Chat settings' }).click();
    await expect(
      page.getByRole('textbox', { name: 'System prompt' }),
    ).toHaveValue('Persistent system instructions');
    await expect(
      page.getByRole('combobox', { name: 'Reasoning effort' }),
    ).toContainText('Medium');
    await expect(
      page.getByRole('spinbutton', { name: 'Top P', exact: true }),
    ).toHaveValue('0.85');
    await page.keyboard.press('Escape');
  });
  await check(
    'Launch builds the install-and-launch command for the chosen app',
    async () => {
      await page
        .getByRole('button', { name: 'Developer', exact: true })
        .click();
      await page.getByRole('button', { name: 'Connect an app' }).click();
      await expect(
        page.getByRole('tab', { name: 'Launch', exact: true }),
      ).toHaveAttribute('aria-selected', 'true');
      await page.getByRole('combobox', { name: 'Connection model' }).click();
      await page
        .getByRole('option', { name: fixture.profile.name, exact: true })
        .click();
      const command = page.getByLabel('Launch command', { exact: true });
      const apps = page.getByRole('radiogroup', { name: 'App to launch' });
      await expect(
        apps.getByRole('radio', { name: 'Claude Code', exact: true }),
      ).toHaveAttribute('aria-checked', 'true');
      await expect(command).toContainText(
        'model-deck launch claude --model ' + fixture.profile.id,
      );
      await apps.getByRole('radio', { name: 'Codex CLI', exact: true }).click();
      const text = await command.innerText();
      const origin = new URL(state.apiBase).origin;
      assert.ok(
        text.startsWith(
          'curl -fsS --create-dirs -o ~/.local/bin/model-deck ' +
            origin +
            '/model-deck/cli && ',
        ),
        text,
      );
      assert.ok(
        text.endsWith(
          ' && ~/.local/bin/model-deck launch codex --model ' +
            fixture.profile.id,
        ),
        text,
      );
      const tab = page.getByRole('tabpanel', { name: 'Launch' });
      await expect(tab).toContainText('~/.codex/config.toml stays as it is.');
      await expect(
        tab.locator('code', {
          hasText: 'model-deck launch codex --model ' + fixture.profile.id,
        }),
      ).toBeVisible();
      await page
        .context()
        .grantPermissions(['clipboard-read', 'clipboard-write']);
      await page.getByRole('button', { name: 'Copy launch command' }).click();
      assert.equal(
        await page.evaluate(() => navigator.clipboard.readText()),
        text,
      );
      const noTools = 'This model has no tool calling';
      await expect(tab).not.toContainText(noTools);
      fixture.profile.capabilities.tools = false;
      await expect(tab).toContainText(noTools);
      fixture.profile.capabilities.tools = true;
      await expect(tab).not.toContainText(noTools);
      await page.screenshot({ path: '.test-output/launch-command.png' });
      const systems = page.getByRole('radiogroup', {
        name: 'Operating system',
      });
      await expect(
        systems.getByRole('radio', { name: 'Mac or Linux', exact: true }),
      ).toHaveAttribute('aria-checked', 'true');
      await systems
        .getByRole('radio', { name: 'Windows', exact: true })
        .click();
      const rerun =
        'python $HOME\\.model-deck\\model-deck.py launch codex --model ' +
        fixture.profile.id;
      await expect(command).toHaveText(
        'New-Item -ItemType Directory -Force $HOME\\.model-deck | Out-Null;' +
          ' Invoke-WebRequest -UseBasicParsing ' +
          origin +
          '/model-deck/cli -OutFile $HOME\\.model-deck\\model-deck.py; ' +
          rerun,
      );
      await expect(tab.locator('.launch-command')).toContainText('PowerShell');
      await expect(tab).toContainText(
        'After the first run, ' +
          rerun +
          ' starts it again without downloading.',
      );
      await expect(tab).not.toContainText('~/.local/bin');
      const copy = page.getByRole('button', { name: 'Copy launch command' });
      await copy.click();
      assert.equal(
        await page.evaluate(() => navigator.clipboard.readText()),
        await command.innerText(),
      );
      await page.screenshot({ path: '.test-output/launch-windows.png' });
      await apps
        .getByRole('radio', { name: 'ChatGPT app', exact: true })
        .click();
      await expect(command).toHaveText(
        'The ChatGPT app setup needs a Mac for now.',
      );
      await expect(copy).toBeDisabled();
      await expect(tab).not.toContainText('After the first run');
      await expect(tab).not.toContainText('on that Mac');
      await page.screenshot({
        path: '.test-output/launch-windows-chatgpt.png',
      });
      await systems
        .getByRole('radio', { name: 'Mac or Linux', exact: true })
        .click();
      await expect(command).toContainText(
        ' && ~/.local/bin/model-deck launch chatgpt --model ' +
          fixture.profile.id,
      );
      await expect(copy).toBeEnabled();
      await expect(tab).toContainText('on that Mac');
      await page.keyboard.press('Escape');
    },
  );
  await check('Launch starts on Windows in a Windows browser', async () => {
    const windows = await browser.newContext({
      viewport: { width: 1440, height: 1000 },
      userAgent:
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36' +
        ' (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36',
    });
    const windowsPage = await windows.newPage();
    windowsPage.on('pageerror', (error) => errors.push(error.message));
    await windowsPage.route('**/api/deck/**', fixture.route);
    await windowsPage.goto(base + '/?view=developer');
    await windowsPage.getByRole('button', { name: 'Connect an app' }).click();
    await expect(
      windowsPage
        .getByRole('radiogroup', { name: 'Operating system' })
        .getByRole('radio', { name: 'Windows', exact: true }),
    ).toHaveAttribute('aria-checked', 'true');
    await expect(
      windowsPage.getByLabel('Launch command', { exact: true }),
    ).toContainText(
      '; python $HOME\\.model-deck\\model-deck.py launch claude --model ',
    );
    await windows.close();
  });
  await check(
    'OpenCode model and full exports preserve selected settings and copy scope',
    async () => {
      await page
        .getByRole('button', { name: 'Developer', exact: true })
        .click();
      await page.getByRole('button', { name: 'Connect an app' }).click();
      await page.getByRole('combobox', { name: 'Connection model' }).click();
      await page
        .getByRole('option', { name: 'Test CPU profile', exact: true })
        .click();
      await page.getByRole('tab', { name: 'OpenCode', exact: true }).click();
      await expect(
        page.getByRole('tab', { name: 'OpenCode model', exact: true }),
      ).toHaveAttribute('aria-selected', 'true');
      const entry = await page.getByLabel('OpenCode model entry').innerText();
      const models = JSON.parse('{' + entry + '}');
      assert.deepEqual(Object.keys(models), ['deck-' + 'd'.repeat(16)]);
      const existing = JSON.parse(
        '{"kept-model":{"name":"Keep me"},' + entry + '}',
      );
      assert.equal(existing['kept-model'].name, 'Keep me');
      await page
        .context()
        .grantPermissions(['clipboard-read', 'clipboard-write']);
      await page.getByRole('button', { name: 'Copy OpenCode model' }).click();
      assert.equal(
        await page.evaluate(() => navigator.clipboard.readText()),
        entry,
      );
      await page
        .getByRole('tab', { name: 'Whole configuration', exact: true })
        .click();
      const config = JSON.parse(
        await page.getByLabel('OpenCode configuration').innerText(),
      );
      const saved =
        config.provider['model-deck'].models['deck-' + 'd'.repeat(16)];
      assert.deepEqual(config.provider['model-deck'].models, models);
      assert.equal(saved.limit.context, 4096);
      assert.equal(saved.options.seed, 42);
      assert.equal(saved.options.top_p, 0.9);
      assert.equal(saved.options.chat_template_kwargs.reasoning_effort, 'high');
      assert.equal(
        saved.variants.fast.chat_template_kwargs.enable_thinking,
        false,
      );
      await expect(
        page.getByRole('button', { name: 'Copy OpenCode config' }),
      ).toBeVisible();
      await page.getByRole('button', { name: 'Copy OpenCode config' }).click();
      assert.deepEqual(
        JSON.parse(await page.evaluate(() => navigator.clipboard.readText())),
        config,
      );
      await page.getByRole('combobox', { name: 'Connection model' }).click();
      await page
        .getByRole('option', { name: fixture.profile.name, exact: true })
        .click();
      await page
        .getByRole('tab', { name: 'OpenCode model', exact: true })
        .click();
      const changed = JSON.parse(
        '{' + (await page.getByLabel('OpenCode model entry').innerText()) + '}',
      );
      assert.deepEqual(Object.keys(changed), [fixture.profile.id]);
      await page.getByRole('tab', { name: 'API request', exact: true }).click();
      await expect(
        page.getByLabel('Streaming request', { exact: true }),
      ).toContainText(fixture.profile.id);
      await page.getByRole('tab', { name: 'OpenCode', exact: true }).click();
      await page.screenshot({ path: '.test-output/opencode-settings.png' });
      await page.keyboard.press('Escape');
    },
  );
  await check(
    'developer monitor details and deep link restore the right chat',
    async () => {
      await page
        .getByRole('button', { name: 'Developer', exact: true })
        .click();
      await page
        .getByRole('button', { name: /Inspect request/ })
        .first()
        .click();
      await expect(
        page.getByRole('heading', { name: 'Request details' }),
      ).toBeVisible();
      await expect
        .poll(() =>
          page
            .locator('[data-slot=sheet-content]')
            .evaluate((e) => Number(getComputedStyle(e).opacity)),
        )
        .toBe(1);
      await page.screenshot({
        path: '.test-output/developer-details.png',
        fullPage: true,
      });
      await expect(
        page.getByLabel('Assembled response', { exact: true }).filter({
          hasText: 'Diagnostic complete. Your model is responding.',
        }),
      ).toBeVisible();
      await page.getByRole('button', { name: 'Open chat' }).click();
      await page.reload();
      await expect(page.locator('.message-assistant').last()).toContainText(
        'Diagnostic complete.',
      );
    },
  );
  await check(
    'a second conversation sends while another reply runs',
    async () => {
      const composer = page.getByRole('textbox', {
        name: 'Message your model',
      });
      await composer.fill('Long question');
      await page.getByRole('button', { name: 'Send message' }).click();
      await expect(
        page.getByRole('button', { name: 'Stop', exact: true }),
      ).toBeVisible();
      const first = [...chats.values()][0];
      assert.equal(chats.size, 1);
      await page.getByRole('button', { name: 'New conversation' }).click();
      await expect(page.locator('.lock-banner')).toHaveCount(0);
      await composer.fill('Parallel question');
      await expect(
        page.getByRole('button', { name: 'Send message' }),
      ).toBeEnabled();
      await page.getByRole('button', { name: 'Send message' }).click();
      await expect(
        page.getByRole('button', { name: 'Stop', exact: true }),
      ).toBeVisible();
      assert.equal(chats.size, 2);
      const second = [...chats.values()][1];
      assert.ok(first.activeRequest && second.activeRequest);
      await expect(page.locator('.chat-history-list .live-pulse')).toHaveCount(
        2,
      );
      // The sidebar shows the machine's requests instead of a lock banner.
      await expect(
        page.locator('.sidebar-machines .lane-activity').first(),
      ).toContainText('request');
      done(second);
      done(first);
      await expect(page.locator('.message-assistant').last()).toContainText(
        'Diagnostic complete.',
      );
      await page
        .locator('.chat-history-list button')
        .filter({ hasText: 'Long question' })
        .click();
      await expect(page.locator('.message-user').last()).toHaveText(
        /Long question/,
      );
      await expect(page.locator('.message-assistant').last()).toContainText(
        'Diagnostic complete.',
      );
    },
  );
  await check('request outage is explicit and recovers', async () => {
    await page.getByRole('button', { name: 'Developer', exact: true }).click();
    fixture.flags.requestOffline = true;
    await expect(
      page.locator('[role=alert]:not(#__next-route-announcer__)'),
    ).toContainText('machine connection ended');
    fixture.flags.requestOffline = false;
    await expect(
      page.locator('[role=alert]:not(#__next-route-announcer__)'),
    ).toHaveCount(0);
  });
  await check('offline locks runtime actions', async () => {
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    fixture.flags.offline = true;
    await expect(
      page.locator('[role=alert]:not(#__next-route-announcer__)'),
    ).toContainText('machine connection ended');
    await expect(
      page.getByRole('button', { name: 'Load', exact: true }).first(),
    ).toBeDisabled();
    fixture.flags.offline = false;
    await expect(
      page.locator('[role=alert]:not(#__next-route-announcer__)'),
    ).toHaveCount(0);
  });
  await page.screenshot({
    path: '.test-output/library-desktop.png',
    fullPage: true,
  });
  await check('mobile layout stays within viewport', async () => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.reload();
    await expect(
      page.getByRole('heading', { name: 'Library', exact: true }),
    ).toBeVisible();
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
      true,
    );
    await page.screenshot({
      path: '.test-output/library-mobile.png',
      fullPage: true,
    });
  });
  await check('authorization loss clears all private datasets', async () => {
    await page.setViewportSize({ width: 1440, height: 1000 });
    fixture.flags.unauthorized = true;
    await expect(
      page.locator('[role=alert]:not(#__next-route-announcer__)'),
    ).toContainText('only to its owner');
    await expect(
      page.getByText('Diagnostic model', { exact: true }),
    ).toHaveCount(0);
    await expect(page.locator('.chat-workspace')).toHaveCount(0);
  });
  assert.deepEqual(errors, []);
  console.log('PASS browser console clean');
  console.log(`Completed ${checks + 1} browser workflows.`);
} catch (error) {
  await page.screenshot({ path: '.test-output/failure.png', fullPage: true });
  throw error;
} finally {
  await browser.close();
}

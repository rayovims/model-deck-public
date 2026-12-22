import { chromium, webkit, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { createDeckFixture } from './fixtures.mjs';
const base = process.env.E2E_BASE || 'http://localhost:4310';
await mkdir('.test-output/mobile', { recursive: true });
for (const engine of [chromium, webkit]) {
  const name = engine.name();
  const browser = await engine.launch(
    name === 'chromium' ? { channel: 'chrome' } : {},
  );
  const context = await browser.newContext({
    viewport: { width: 440, height: 956 },
    deviceScaleFactor: 3,
    isMobile: true,
    hasTouch: true,
  });
  const page = await context.newPage();
  const fixture = createDeckFixture(),
    errors = [];
  fixture.state.artifacts = [fixture.artifact()];
  fixture.state.models.push({
    ...fixture.profile,
    id: 'deck-' + 'd'.repeat(16),
    name: 'Fixture Qwen3 0.6B · Personal profile with a long model name',
    managed: true,
    artifactId: fixture.artifact().id,
    capabilities: { ...fixture.profile.capabilities, contextMode: 'update' },
  });
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('**/api/deck/**', fixture.route);
  async function navigate(label) {
    const tab = page
      .locator('nav[aria-label="Destinations"]')
      .getByRole('button', { name: label, exact: true });
    await tab.tap();
    await expect(tab).toHaveAttribute('aria-current', 'page');
  }
  async function bounds(selector) {
    return page.locator(selector).evaluateAll((elements) =>
      elements
        .filter((e) => e.getBoundingClientRect().width > 0)
        .map((e) => ({
          label: e.getAttribute('aria-label') || e.textContent?.slice(0, 40),
          width: e.getBoundingClientRect().width,
          height: e.getBoundingClientRect().height,
          left: e.getBoundingClientRect().left,
          right: e.getBoundingClientRect().right,
          top: e.getBoundingClientRect().top,
          bottom: e.getBoundingClientRect().bottom,
        })),
    );
  }
  async function fits(selector) {
    for (const r of await bounds(selector)) {
      assert.ok(
        r.left >= -1 && r.right <= page.viewportSize().width + 1,
        `${name} horizontal overflow ${JSON.stringify(r)}`,
      );
    }
  }
  async function dialogFits() {
    const r = (await bounds('[role="dialog"]'))[0];
    assert.ok(
      r && r.top >= -1 && r.bottom <= page.viewportSize().height + 1,
      `${name} dialog outside viewport ${JSON.stringify(r)}`,
    );
  }
  try {
    await page.goto(base + '/?view=discover');
    await expect(page.locator('.hub-row')).toHaveCount(1);
    await fits('.workspace, .page-body, .searchbar, .hub-row');
    await page.locator('.hub-row').tap();
    await expect(page.getByText('Revision', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Download', exact: true }).tap();
    await expect(page.getByRole('dialog', { name: 'Downloads' })).toBeVisible();
    await page.getByRole('button', { name: 'Pause', exact: true }).tap();
    await expect(page.getByText('Paused', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Resume', exact: true }).tap();
    await page.getByRole('button', { name: 'Cancel', exact: true }).tap();
    await expect
      .poll(() => fixture.state.downloads[0].status)
      .toBe('cancelled');
    await page.getByRole('button', { name: 'Close', exact: true }).tap();
    await navigate('Library');
    await expect(
      page.getByRole('heading', { name: 'Library', exact: true }),
    ).toBeVisible();
    await fits(
      '.model-table, .model-table tbody tr, .model-table .table-actions',
    );
    for (const r of await bounds('.model-table button'))
      assert.ok(
        r.width >= 44 && r.height >= 44,
        `Small touch target ${JSON.stringify(r)}`,
      );
    await page.screenshot({ path: `.test-output/mobile/${name}-library.png` });
    await page
      .getByRole('button', {
        name: 'Settings for Diagnostic model',
        exact: true,
      })
      .tap();
    await dialogFits();
    const temp = page.getByRole('spinbutton', { name: 'Default temperature' });
    assert.ok(
      (await temp.evaluate((e) => parseFloat(getComputedStyle(e).fontSize))) >=
        16,
    );
    await temp.fill('0.2');
    await page.getByRole('combobox', { name: 'Reasoning effort' }).tap();
    await page.getByRole('option', { name: 'High', exact: true }).tap();
    await page.getByRole('button', { name: 'Save model defaults' }).tap();
    await expect(page.getByRole('dialog')).toBeHidden();
    await navigate('Chat');
    await expect(
      page.getByRole('textbox', { name: 'Message your model' }),
    ).toBeVisible();
    await page.getByRole('button', { name: 'Chat settings' }).tap();
    await dialogFits();
    await page
      .getByRole('textbox', { name: 'System prompt' })
      .fill('Mobile settings diagnostic');
    await page
      .getByRole('button', { name: 'Save settings', exact: true })
      .tap();
    await expect(page.getByRole('dialog')).toBeHidden();
    const composer = page.getByRole('textbox', { name: 'Message your model' });
    await composer.fill('First line');
    await composer.press('Enter');
    await composer.pressSequentially('Second line');
    await expect(composer).toHaveValue('First line\nSecond line');
    assert.equal(fixture.state.activeRequests, 0);
    await page.getByRole('button', { name: 'Send message' }).tap();
    await expect(
      page.getByRole('button', { name: 'Stop', exact: true }),
    ).toBeVisible();
    await fits('.composer, .chat-toolbar, .lock-banner');
    await composer.fill('Queued on the phone');
    await page.getByRole('button', { name: 'Queue message' }).tap();
    await expect(page.locator('.queued-message')).toHaveText(
      /Queued on the phone/,
    );
    await fits('.composer, .queued-message');
    await page.screenshot({ path: `.test-output/mobile/${name}-queued.png` });
    await page.getByRole('button', { name: 'Stop', exact: true }).tap();
    await expect(page.locator('.message-assistant')).toContainText('Stopped');
    await page.getByRole('button', { name: 'Remove queued message' }).tap();
    await expect(page.locator('.queued-message')).toHaveCount(0);
    await page.getByRole('button', { name: 'Retry', exact: true }).tap();
    const chat = [...fixture.chats.values()][0];
    fixture.done(chat);
    await expect(page.locator('.message-assistant')).toContainText(
      'Diagnostic complete',
    );
    await page.screenshot({ path: `.test-output/mobile/${name}-chat.png` });
    // Short viewport exercises the same resize path used by the software keyboard.
    await page.setViewportSize({ width: 440, height: 420 });
    await expect
      .poll(async () => (await bounds('.composer'))[0].bottom)
      .toBeLessThanOrEqual(420);
    await page.getByRole('button', { name: 'Chat settings' }).tap();
    await dialogFits();
    await page
      .getByRole('button', { name: 'Save settings', exact: true })
      .tap();
    await page.setViewportSize({ width: 956, height: 440 });
    await expect
      .poll(async () => (await bounds('.composer'))[0].bottom)
      .toBeLessThanOrEqual(440);
    await fits('.workspace, .composer, .chat-toolbar');
    await expect(
      page.getByRole('button', { name: 'New conversation' }),
    ).toBeVisible();
    await expect(page.locator('nav[aria-label="Destinations"]')).toBeVisible();
    await expect(page.locator('.rail')).toHaveCount(0);
    await page.screenshot({
      path: `.test-output/mobile/${name}-landscape.png`,
    });
    // Safari's landscape keyboard can leave 72px, or just 26px with expanded tabs.
    // Check an existing chat, where Retry shares the space with Send and Stop.
    for (const height of [72, 26]) {
      await page.setViewportSize({ width: 956, height });
      await composer.fill('Compact keyboard diagnostic');
      await expect
        .poll(async () => (await bounds('.composer'))[0].bottom)
        .toBeLessThanOrEqual(height);
      for (const box of await bounds(
        '.composer textarea, .composer-controls',
      )) {
        assert.ok(box.top >= -1 && box.bottom <= height + 1);
      }
      await fits('.composer textarea, .composer-controls');
      await expect(
        page.getByRole('button', { name: 'Retry', exact: true }),
      ).toBeVisible();
      await page.getByRole('button', { name: 'Send message' }).tap();
      await page.getByRole('button', { name: 'Stop', exact: true }).tap();
      await expect(
        page.getByRole('button', { name: 'Send message' }),
      ).toBeVisible();
    }
    await page.setViewportSize({ width: 440, height: 956 });
    await expect(
      page.getByRole('button', { name: 'New conversation' }),
    ).toBeVisible();
    await navigate('Developer');
    const inspect = page
      .getByRole('button', { name: /^Inspect request / })
      .first();
    await expect(inspect).toBeVisible();
    assert.ok((await inspect.boundingBox()).height >= 44);
    await inspect.tap();
    await expect(
      page.getByRole('heading', { name: 'Request details' }),
    ).toBeVisible();
    await expect
      .poll(async () => (await bounds('.request-sheet'))[0].right)
      .toBeLessThanOrEqual(441);
    await page.getByRole('button', { name: 'Close', exact: true }).tap();
    await page.getByRole('button', { name: 'Connect an app' }).tap();
    await dialogFits();
    await page.getByRole('combobox', { name: 'Connection model' }).tap();
    const option = page.getByRole('option', {
      name: 'Fixture Qwen3 0.6B · Personal profile with a long model name',
      exact: true,
    });
    await expect(option).toBeVisible();
    await fits('[role="option"]');
    await option.tap();
    await fits('.copy-field, .code-block');
    await expect(
      page.getByRole('tab', { name: 'Launch', exact: true }),
    ).toHaveAttribute('aria-selected', 'true');
    await page.getByRole('radio', { name: 'Codex CLI', exact: true }).tap();
    const launch = await page
      .getByLabel('Launch command', { exact: true })
      .innerText();
    assert.ok(
      launch.includes(
        new URL(fixture.state.apiBase).origin + '/model-deck/cli ',
      ) &&
        launch.endsWith(
          '/model-deck launch codex --model deck-' + 'd'.repeat(16),
        ),
      launch,
    );
    await fits('.launch-choices [role="radio"], .code-block');
    await page.getByRole('button', { name: 'Copy launch command' }).tap();
    await expect(
      page.getByRole('button', { name: 'Copy launch command' }),
    ).toContainText('Copied');
    await page.screenshot({ path: `.test-output/mobile/${name}-launch.png` });
    await page.getByRole('tab', { name: 'OpenCode', exact: true }).tap();
    await expect(
      page.getByRole('tab', { name: 'OpenCode model', exact: true }),
    ).toHaveAttribute('aria-selected', 'true');
    const models = JSON.parse(
      '{' + (await page.getByLabel('OpenCode model entry').innerText()) + '}',
    );
    assert.deepEqual(Object.keys(models), ['deck-' + 'd'.repeat(16)]);
    await page.getByRole('button', { name: 'Copy OpenCode model' }).tap();
    await expect(
      page.getByRole('button', { name: 'Copy OpenCode model' }),
    ).toContainText('Copied');
    await fits(
      '.opencode-export [role="tablist"], .opencode-export [role="tab"]',
    );
    await page
      .getByRole('tab', { name: 'Whole configuration', exact: true })
      .tap();
    const full = JSON.parse(
      await page.getByLabel('OpenCode configuration').innerText(),
    );
    assert.deepEqual(full.provider['model-deck'].models, models);
    await page.getByRole('button', { name: 'Copy OpenCode config' }).tap();
    await expect(
      page.getByRole('button', { name: 'Copy OpenCode config' }),
    ).toContainText('Copied');
    await page.setViewportSize({ width: 375, height: 812 });
    await page.getByRole('tab', { name: 'OpenCode model', exact: true }).tap();
    await dialogFits();
    await fits(
      '.opencode-export [role="tablist"], .opencode-export [role="tab"], .code-block',
    );
    await page.screenshot({ path: `.test-output/mobile/${name}-opencode.png` });
    await page.getByRole('tab', { name: 'Launch', exact: true }).tap();
    await dialogFits();
    await fits('.launch-choices [role="radio"], .code-block');
    await page.screenshot({
      path: `.test-output/mobile/${name}-launch-375.png`,
    });
    await page.getByRole('radio', { name: 'Windows', exact: true }).tap();
    await expect(
      page.getByLabel('Launch command', { exact: true }),
    ).toContainText(
      '; python $HOME\\.model-deck\\model-deck.py launch codex --model deck-' +
        'd'.repeat(16),
    );
    await dialogFits();
    await fits('.launch-choices [role="radio"], .code-block');
    await page.screenshot({
      path: `.test-output/mobile/${name}-launch-windows-375.png`,
    });
    await page.getByRole('radio', { name: 'Mac or Linux', exact: true }).tap();
    await page.setViewportSize({ width: 440, height: 956 });
    await page.getByRole('button', { name: 'Close', exact: true }).tap();
    fixture.flags.offline = true;
    await expect(
      page
        .getByText('The machine connection ended. Retry shortly.', {
          exact: true,
        })
        .first(),
    ).toBeVisible();
    await fits('.connection-error');
    fixture.flags.offline = false;
    await expect(
      page.getByText('The machine connection ended. Retry shortly.', {
        exact: true,
      }),
    ).toHaveCount(0);
    await page.setViewportSize({ width: 375, height: 812 });
    await navigate('Library');
    await fits('.model-table tbody tr, .model-table .table-actions');
    await page
      .getByRole('button', {
        name: 'Settings for Diagnostic model',
        exact: true,
      })
      .tap();
    await dialogFits();
    await page.getByRole('button', { name: 'Close', exact: true }).tap();
    assert.deepEqual(errors, []);
    console.log(
      `PASS ${name}: iPhone 17 Pro Max portrait, 72px and 26px compact viewports, landscape, 375px, navigation, downloads, model/chat settings, multiline send/stop/retry, request details, launch and OpenCode copy, offline recovery, touch targets, console`,
    );
  } catch (error) {
    await page.screenshot({ path: `.test-output/mobile/${name}-failure.png` });
    console.error(
      await bounds(
        '.workspace, .notice, .lock-banner, .load-banner, .chat-workspace, .chat-main, .messages, .composer-area, .composer, .composer textarea, .composer-controls',
      ),
    );
    throw error;
  } finally {
    await browser.close();
  }
}

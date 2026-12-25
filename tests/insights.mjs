import { chromium, webkit, expect } from '@playwright/test';
import { createDeckFixture } from './fixtures.mjs';
import { mkdir } from 'node:fs/promises';
import assert from 'node:assert/strict';
const base = process.env.E2E_BASE || 'http://localhost:4310';
await mkdir('.test-output', { recursive: true });
for (const { name, type, viewport } of [
  { name: 'desktop', type: chromium, viewport: { width: 1440, height: 1000 } },
  { name: 'iphone', type: webkit, viewport: { width: 440, height: 956 } },
]) {
  const browser = await type.launch({
    headless: true,
    ...(name === 'desktop' ? { channel: 'chrome' } : {}),
  });
  const page = await browser.newPage({
    viewport,
    ...(name === 'iphone'
      ? { isMobile: true, hasTouch: true, deviceScaleFactor: 3 }
      : {}),
  });
  const fixture = createDeckFixture();
  page.setDefaultTimeout(12000);
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.route('**/api/deck/**', fixture.route);
  async function navigate(label) {
    await page
      .getByRole('button', { name: new RegExp('^' + label + '( \\d+)?$') })
      .first()
      .click();
  }
  try {
    await page.goto(base + '/?view=discover');
    await expect(page.locator('.hub-row')).toHaveCount(1);
    await navigate('Chat');
    await page
      .getByRole('textbox', { name: 'Message your model' })
      .fill('Diagnostic prompt for live insights');
    await page
      .getByRole('button', { name: 'Send message', exact: true })
      .click();
    const progress = page.getByRole('progressbar', {
      name: 'Prompt processing progress',
    });
    await expect(progress).toHaveAttribute('aria-valuenow', '50');
    const trace = fixture.traces[0];
    trace.promptProgress = {
      total: 8192,
      processed: 6144,
      cache: 2048,
      time_ms: 4000,
    };
    trace.promptTokens = 8192;
    trace.promptTps = 1024;
    await expect(progress).toHaveAttribute('aria-valuenow', '75');
    await expect(page.locator('.prefill-metrics')).toContainText(
      '2,048 cached',
    );
    trace.contextUsed = 6144;
    // The desk reads context off the instrument column; the phone keeps the
    // compact line in the panel.
    await expect(
      page.locator(
        name === 'desktop' ? '.chat-reply-rows' : '.chat-model-context',
      ),
    ).toContainText(
      name === 'desktop' ? '75% of 8,192' : '75% of 8,192 context used',
    );
    await page.screenshot({ path: `.test-output/insights-${name}-chat.png` });
    await navigate('Developer');
    await expect(page.locator('.live-api-row').first()).toContainText(
      'OpenAI Chat Completions',
    );
    await expect(page.getByLabel('Live generation rate')).toHaveText('—');
    await expect(page.locator('.request-log')).toContainText(
      `POST /v1/chat/completions from ${await page.title()} chat for Diagnostic model`,
    );
    await expect(page.locator('.live-facts')).toContainText('1 of 4 busy');
    await expect(page.getByLabel('Reply text')).toContainText(
      'Waiting for the first token',
    );
    trace.status = 'generating';
    trace.decodeTps = 38.4;
    trace.completionTokens = 96;
    await expect(page.getByLabel('Live generation rate')).toHaveText('38.4');
    await expect(page.getByLabel('Requests in flight')).toContainText(
      '96 tokens',
    );
    trace.status = 'processing';
    await page.getByRole('button', { name: 'Request details' }).click();
    const dialog = page.getByRole('dialog', { name: 'Request details' });
    await expect(
      dialog.getByLabel('Assembled response', { exact: true }),
    ).toContainText('Waiting for');
    const chat = fixture.chats.get(trace.chatId);
    chat.messages.at(-1).content = 'Partial response from Spark';
    trace.status = 'generating';
    trace.generatedChunks = 4;
    await expect(
      dialog.getByLabel('Assembled response', { exact: true }),
    ).toContainText('Partial response from Spark');
    chat.messages.at(-1).content += ' — streaming update';
    await expect(
      dialog.getByLabel('Assembled response', { exact: true }),
    ).toContainText('streaming update');
    await dialog.getByRole('tab', { name: 'Request', exact: true }).click();
    await expect(
      dialog.getByLabel('Request body', { exact: true }),
    ).toContainText('Diagnostic prompt for live insights');
    await dialog.getByRole('button', { name: 'Copy request body' }).click();
    await dialog.getByRole('tab', { name: 'Stream events' }).click();
    await expect(
      dialog
        .getByRole('tabpanel', { name: 'Stream events' })
        .locator('.payload-preview'),
    ).toContainText('streaming update');
    await dialog.getByRole('tab', { name: 'Response', exact: true }).click();
    await page.screenshot({
      path: `.test-output/insights-${name}-inspector.png`,
    });
    fixture.flags.detailOffline = true;
    await expect(
      dialog.getByText('Request details connection ended.'),
    ).toBeVisible();
    fixture.flags.detailOffline = false;
    await expect(
      dialog.getByText('Request details connection ended.'),
    ).toHaveCount(0);
    fixture.done(chat);
    await expect(
      dialog.getByLabel('Assembled response', { exact: true }),
    ).toContainText('Diagnostic complete.');
    await page.keyboard.press('Escape');
    trace.source = 'personal';
    trace.chatId = undefined;
    trace.api = 'Anthropic Messages';
    trace.endpoint = '/v1/messages';
    trace.engine = 'vllm';
    trace.testResponse = 'LAN API response';
    await page
      .getByRole('textbox', { name: 'Filter requests' })
      .fill('/v1/messages');
    await expect(
      page.getByRole('button', { name: 'Inspect request ' + trace.id }),
    ).toBeVisible();
    await page
      .getByRole('button', { name: 'Inspect request ' + trace.id })
      .click();
    await expect(
      dialog.getByLabel('Assembled response', { exact: true }),
    ).toContainText('LAN API response');
    await page.keyboard.press('Escape');
    trace.status = 'queued';
    trace.completedAt = null;
    trace.promptProgress = null;
    trace.phaseStartedAt = Date.now() / 1000;
    await expect(page.getByLabel('Requests in flight')).toContainText(
      'waiting for a sequence',
    );
    await expect(
      page
        .getByText(
          'Waiting for a free sequence. Requests run in the order they arrived.',
        )
        .first(),
    ).toBeVisible();
    trace.status = 'processing';
    await expect(
      page.getByText(/Waiting for the runtime to admit this prompt/).first(),
    ).toBeVisible();
    await expect(
      page.getByRole('progressbar', { name: 'Prompt processing', exact: true }),
    ).not.toHaveAttribute('aria-valuenow', /.+/);
    trace.promptProgressSource = 'calibrating';
    trace.promptTokens = 108903;
    await expect(
      page.getByText(/Processing 108.9K tokens/).first(),
    ).toBeVisible();
    trace.promptProgressSource = 'shared';
    await expect(
      page.getByText(/token counters cannot be split between them/).first(),
    ).toBeVisible();
    trace.promptProgressSource = 'counters';
    trace.promptProgress = {
      total: 32768,
      processed: 8192,
      cache: 2048,
      time_ms: 4000,
    };
    trace.promptTps = 1536;
    await expect(
      page
        .getByText(/Token counts read from the runtime’s scheduler counters/)
        .first(),
    ).toBeVisible();
    await expect(
      page.getByRole('progressbar', {
        name: 'Prompt processing progress',
        exact: true,
      }),
    ).toHaveAttribute('aria-valuenow', '25');
    await expect(page.getByText('2,048 cached').first()).toBeVisible();
    trace.promptProgressSource = 'runtime';
    await expect(
      page.getByText(/Token counts reported by the runtime/).first(),
    ).toBeVisible();
    trace.promptProgress = null;
    trace.promptProgressSource = null;
    // A cached turn's few new tokens give no speed, only the least it was.
    Object.assign(trace, {
      status: 'completed',
      completedAt: Date.now() / 1000,
      promptTokens: 9020,
      cacheTokens: 9000,
      promptTps: null,
      promptTpsAtLeast: 151.24,
    });
    await expect(
      page.locator('.live-facts > *', { hasText: 'Prompt processing' }),
    ).toContainText('≥ 151.2 tok/s');
    await expect(page.locator('.request-prompt').last()).toHaveText('≥ 151.2');
    await expect(page.locator('.request-log')).toContainText(
      'prompt 9,020 tokens, 9,000 cached at ≥ 151.2 tok/s',
    );
    Object.assign(trace, { status: 'processing', completedAt: null });
    trace.source = 'customer';
    await page.getByRole('button', { name: 'Request details' }).click();
    await expect(
      dialog.getByText(
        'Customer requests retain timing and token counts only.',
      ),
    ).toBeVisible();
    await expect(
      dialog.getByRole('tab', { name: 'Request', exact: true }),
    ).toHaveCount(0);
    if (name === 'iphone') {
      await page.setViewportSize({ width: 956, height: 440 });
      await expect(
        dialog.getByRole('heading', { name: 'Request details' }),
      ).toBeVisible();
      await page.screenshot({
        path: '.test-output/insights-iphone-landscape.png',
      });
    }
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth > innerWidth,
      ),
      false,
    );
    assert.deepEqual(errors, []);
    console.log(
      `PASS ${name}: measured prefill, live API request/response, events, reconnect, terminal refresh, LAN filtering and customer privacy`,
    );
  } finally {
    await browser.close();
  }
}

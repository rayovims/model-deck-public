import { chromium, webkit, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { createDeckFixture } from './fixtures.mjs';
const base = process.env.E2E_BASE || 'http://localhost:4310';
await mkdir('.test-output/tools', { recursive: true });
for (const setup of [
  { engine: chromium, mobile: false },
  { engine: chromium, mobile: true },
  { engine: webkit, mobile: true },
]) {
  const name = setup.engine.name() + (setup.mobile ? '-phone' : '-desktop');
  const browser = await setup.engine.launch(
    setup.engine === chromium ? { channel: 'chrome' } : {},
  );
  const context = await browser.newContext({
    viewport: setup.mobile
      ? { width: 440, height: 956 }
      : { width: 1440, height: 1000 },
    isMobile: setup.mobile,
    hasTouch: setup.mobile,
  });
  const page = await context.newPage(),
    fixture = createDeckFixture(),
    errors = [];
  fixture.state.artifacts.push({
    id: 'storage-diagnostic',
    revision: 'b'.repeat(40),
    repo: 'Diagnostic/Recognizable-model',
    name: 'Diagnostic copy',
    format: 'gguf',
    files: [],
    total: 24e6,
    destinations: ['head', 'worker'],
    completedAt: new Date().toISOString(),
  });
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('**/api/deck/**', fixture.route);
  async function navigate(label) {
    await page.getByRole('button', { name: label, exact: true }).click();
  }
  async function noOverflow() {
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth + 1,
      ),
      name + ' document overflow',
    );
    for (const box of await page
      .locator('.storage-item, .composer')
      .evaluateAll((items) =>
        items
          .filter((i) => i.getBoundingClientRect().width)
          .map((i) => ({
            left: i.getBoundingClientRect().left,
            right: i.getBoundingClientRect().right,
          })),
      )) {
      assert.ok(
        box.left >= -1 && box.right <= page.viewportSize().width + 1,
        name + ' content overflow',
      );
    }
  }
  try {
    await page.goto(base + '/?view=library');
    await expect(
      page.getByRole('heading', { name: 'Library', exact: true }),
    ).toBeVisible();
    await page.getByRole('tab', { name: 'Free up space' }).click();
    await expect(
      page.getByRole('heading', { name: 'Delete model copies' }),
    ).toBeVisible();
    assert.equal(
      fixture.state.operations.length,
      0,
      'Opening storage must not delete anything',
    );
    const personal = page
      .locator('.storage-item')
      .filter({ hasText: 'Personal archive model' });
    await expect(personal).toBeVisible();
    await expect(
      page
        .locator('.storage-item')
        .filter({ hasText: 'Qualified model' })
        .getByText('Protected', { exact: true }),
    ).toBeVisible();
    await expect(
      page
        .locator('.storage-item')
        .filter({ hasText: 'Qualified model' })
        .getByRole('button'),
    ).toHaveCount(0);
    await noOverflow();
    fixture.state.locked = true;
    fixture.state.activeRequests = 1;
    await expect(
      page.getByText(/Deletion is temporarily disabled/),
    ).toBeVisible();
    await expect(
      personal.getByRole('button', { name: /Delete/ }),
    ).toBeDisabled();
    await page.getByRole('tab', { name: /Runtime profiles/ }).click();
    await page.getByRole('tab', { name: 'Free up space' }).click();
    await expect(personal).toBeVisible();
    fixture.state.locked = false;
    fixture.state.activeRequests = 0;
    await expect(
      personal.getByRole('button', { name: /Delete/ }),
    ).toBeEnabled();
    const storageSearch = page.getByRole('textbox', {
      name: 'Filter stored models',
    });
    await storageSearch.fill('Recognizable-model');
    await expect(personal).toHaveCount(0);
    await expect(
      page.getByText('Diagnostic/Recognizable-model: Diagnostic copy', {
        exact: true,
      }),
    ).toBeVisible();
    await storageSearch.clear();
    await personal.getByRole('button', { name: /Delete/ }).click();
    const review = page.getByRole('alertdialog');
    await expect(
      review.getByText('Personal archive model', { exact: true }),
    ).toBeVisible();
    await review.getByRole('button', { name: 'Keep model' }).click();
    await expect(personal).toBeVisible();
    await personal.getByRole('button', { name: /Delete/ }).click();
    await review.getByRole('button', { name: 'Delete model copy' }).click();
    await expect(personal).toHaveCount(0);
    await page.getByRole('combobox', { name: 'Storage machine' }).click();
    await page.getByRole('option', { name: 'Spark 2', exact: true }).click();
    const copy = page
      .locator('.storage-item')
      .filter({ hasText: 'Diagnostic copy' });
    await copy.getByRole('button', { name: /Delete/ }).click();
    await expect(review.getByText(/selected files from Spark 2/)).toBeVisible();
    await review.getByRole('button', { name: 'Delete model copy' }).click();
    await expect(copy).toHaveCount(0);
    await page.getByRole('combobox', { name: 'Storage machine' }).click();
    await page.getByRole('option', { name: 'Spark 1', exact: true }).click();
    await expect(copy).toBeVisible();
    await copy.getByRole('button', { name: /Delete/ }).click();
    await expect(
      review.getByText('Diagnostic model', { exact: true }),
    ).toBeVisible();
    await review.getByRole('button', { name: 'Keep model' }).click();
    await expect(review).toBeHidden();
    await page.screenshot({
      path: '.test-output/tools/' + name + '-storage.png',
      fullPage: true,
    });
    console.log(
      'PASS ' +
        name +
        ' storage protection, cancel, deletion and copy isolation',
    );

    await navigate('Settings');
    await page
      .getByRole('textbox', { name: 'Brave Search API key' })
      .fill('brave-fixture-key');
    await page
      .getByRole('button', { name: 'Save Brave key', exact: true })
      .click();
    await expect.poll(() => fixture.state.hasBraveKey).toBe(true);
    await expect(
      page.getByRole('dialog', { name: 'Workspace settings' }),
    ).toBeHidden();
    await navigate('Settings');
    await expect(
      page.getByRole('textbox', { name: 'Brave Search API key' }),
    ).toHaveValue('');
    await page
      .getByRole('dialog')
      .getByRole('button', { name: 'Close', exact: true })
      .click();
    await navigate('Chat');
    const web = page.getByRole('button', { name: 'Web tools', exact: true });
    await web.click();
    await expect(web).toHaveAttribute('aria-pressed', 'true');
    const upload = page.getByLabel('Attach image files', { exact: true });
    const file = {
      name: 'diagnostic.png',
      mimeType: 'image/png',
      buffer: Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jr1kAAAAASUVORK5CYII=',
        'base64',
      ),
    };
    await upload.setInputFiles(file);
    await expect(page.getByAltText('Attached diagnostic.png')).toBeVisible();
    await page
      .getByRole('button', { name: 'Remove image diagnostic.png' })
      .click();
    await expect(page.getByAltText('Attached diagnostic.png')).toHaveCount(0);
    await upload.setInputFiles(file);
    await expect(page.getByAltText('Attached diagnostic.png')).toBeVisible();
    await page.getByRole('button', { name: 'Send message' }).click();
    await expect(
      page.getByAltText('diagnostic.png', { exact: true }),
    ).toBeVisible();
    const chat = [...fixture.chats.values()].at(-1);
    assert.equal(chat.parameters.web, true);
    assert.equal(chat.messages[0].images.length, 1);
    assert.ok(
      chat.messages[0].images[0].dataUrl.startsWith('data:image/jpeg;base64,'),
    );
    const event = {
      id: 'call-test',
      name: 'web_search',
      status: 'running',
      arguments: { query: 'model news' },
    };
    chat.messages.at(-1).toolEvents = [event];
    fixture.traces[0].status = 'tools';
    await expect(page.getByText('Working…', { exact: true })).toBeVisible();
    event.status = 'completed';
    event.result = {
      results: [
        {
          title: 'Source result',
          url: 'https://example.org/source',
          description: 'A useful source.',
        },
      ],
    };
    await page.locator('.tool-event summary').click();
    await expect(
      page.getByRole('link', { name: 'Source result', exact: true }),
    ).toHaveAttribute('href', 'https://example.org/source');
    fixture.done(chat);
    chat.messages.at(-1).content =
      'A sourced answer. [Read the source](https://example.org/source).';
    await expect(
      page.getByRole('link', { name: 'Read the source' }),
    ).toBeVisible();
    await page
      .getByRole('button', { name: 'Chat settings', exact: true })
      .click();
    await expect(
      page.getByText(/Output limits and effort do not require a reload/),
    ).toBeVisible();
    await page
      .getByRole('spinbutton', { name: 'Maximum output tokens', exact: true })
      .fill('123');
    await page
      .getByRole('button', { name: 'Save settings', exact: true })
      .click();
    await expect.poll(() => chat.parameters.max_tokens).toBe(123);
    await page.reload();
    await expect(web).toHaveAttribute('aria-pressed', 'true');
    await expect(
      page.getByAltText('diagnostic.png', { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole('link', { name: 'Read the source' }),
    ).toBeVisible();
    await noOverflow();
    await page.screenshot({
      path: '.test-output/tools/' + name + '-chat.png',
      fullPage: true,
    });
    fixture.profile.capabilities.tools = false;
    fixture.profile.capabilities.vision = false;
    await page
      .getByRole('button', { name: 'New conversation', exact: true })
      .click();
    await expect(web).toBeDisabled();
    await expect(
      page.getByRole('button', { name: 'Attach images', exact: true }),
    ).toBeDisabled();
    assert.deepEqual(errors, []);
    console.log(
      'PASS ' +
        name +
        ' Brave key, image upload, web activity, citations, persistence and capability gating',
    );
  } catch (error) {
    await page.screenshot({
      path: '.test-output/tools/' + name + '-failure.png',
      fullPage: true,
    });
    throw error;
  } finally {
    await browser.close();
  }
}

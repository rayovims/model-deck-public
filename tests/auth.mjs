import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';

const base = process.env.E2E_BASE || 'http://localhost:4310';
// Set when the preview runs with OWNLIGHT_TRUST_SITES_IDENTITY=1.
const sites = process.env.E2E_SITES_IDENTITY === '1';
const browser = await chromium.launch({ headless: true, channel: 'chrome' });
await mkdir('.test-output', { recursive: true });
try {
  for (const [name, width, height] of [
    ['desktop', 1280, 900],
    ['phone', 390, 844],
    ['narrow', 320, 640],
  ]) {
    const context = await browser.newContext({ viewport: { width, height } });
    const page = await context.newPage();
    const errors = [];
    let optionsFail = false;
    let sendFail = false;
    let verificationCalls = 0;
    let navigationType;
    page.on('pageerror', (error) => errors.push(error.message));
    // No app or authentication test request can reach the fleet or a provider.
    await page.route('**/api/deck/**', (route) => route.abort());
    await page.route('**/api/auth/**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      if (path.endsWith('/options')) {
        if (optionsFail) return route.abort();
        return route.fulfill({
          json: { google: true, magicLink: true, origin: base },
        });
      }
      if (path.endsWith('/google/start')) {
        navigationType = request.resourceType();
        return route.fulfill({
          contentType: 'text/html',
          body: '<h1>Google navigation fixture</h1>',
        });
      }
      if (path.endsWith('/verify')) {
        verificationCalls++;
        assert.equal(request.postDataJSON().token, 'a'.repeat(64));
        return route.fulfill({
          status: 400,
          json: {
            error:
              'This sign-in link expired or was already used. Request a new one.',
          },
        });
      }
      if (path.endsWith('/magic-link')) {
        assert.equal(request.postDataJSON().email, 'owner@example.com');
        if (sendFail) return route.abort();
        return route.fulfill({
          json: {
            message:
              'If this is the owner’s email, a sign-in link is on its way. It expires in 1 hour.',
          },
        });
      }
      if (path.endsWith('/chatgpt'))
        return route.fulfill({
          json: { redirect: '/signin-with-chatgpt?return_to=%2F' },
        });
      return route.abort();
    });
    await page.route('**/signin-with-chatgpt?*', (route) => {
      navigationType = route.request().resourceType();
      return route.fulfill({
        contentType: 'text/html',
        body: '<h1>ChatGPT navigation fixture</h1>',
      });
    });
    await page.goto(base + '/sign-in?return_to=%2F%3Fview%3Dlibrary');
    await expect(
      page.getByRole('link', { name: 'Continue with Google' }),
    ).toBeVisible();
    await expect(
      page.getByRole('link', { name: 'Continue with Google' }),
    ).toHaveAttribute(
      'href',
      '/api/auth/google/start?return_to=%2F%3Fview%3Dlibrary',
    );
    assert.ok(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    await page.screenshot({
      path: `.test-output/auth-${name}.png`,
      fullPage: true,
    });
    await page.getByLabel('Owner email').fill('owner@example.com');
    sendFail = true;
    await page.getByRole('button', { name: 'Email me a sign-in link' }).click();
    await expect(page.getByRole('alert')).toContainText(
      'connection was interrupted',
    );
    await expect(page.getByLabel('Owner email')).toHaveValue(
      'owner@example.com',
    );
    sendFail = false;
    await page.getByRole('button', { name: 'Email me a sign-in link' }).click();
    await expect(
      page.getByRole('heading', { name: 'Check your inbox' }),
    ).toBeVisible();
    await page.getByRole('button', { name: 'Send another link' }).click();
    await expect(page.getByLabel('Owner email')).toHaveValue(
      'owner@example.com',
    );
    await page.getByRole('link', { name: 'Continue with Google' }).click();
    await expect(
      page.getByRole('heading', { name: 'Google navigation fixture' }),
    ).toBeVisible();
    assert.equal(navigationType, 'document');
    await page.goto(base + '/sign-in/confirm#token=' + 'a'.repeat(64));
    await expect(
      page.getByRole('button', { name: 'Sign me in' }),
    ).toBeEnabled();
    assert.equal(verificationCalls, 0);
    await expect(page).toHaveURL(base + '/sign-in/confirm');
    await page.getByRole('button', { name: 'Sign me in' }).click();
    await expect(page.getByRole('alert')).toContainText(
      'expired or was already used',
    );
    assert.equal(verificationCalls, 1);
    await page
      .getByRole('link', { name: 'Request a new sign-in link' })
      .click();
    await expect(page.getByLabel('Owner email')).toBeVisible();
    optionsFail = true;
    await page.reload();
    await expect(
      page.getByRole('button', { name: 'Retry sign-in options' }),
    ).toBeVisible();
    optionsFail = false;
    await page.getByRole('button', { name: 'Retry sign-in options' }).click();
    await expect(
      page.getByRole('link', { name: 'Continue with Google' }),
    ).toBeVisible();
    if (sites) {
      await page.getByRole('button', { name: 'Continue with ChatGPT' }).click();
      await expect(
        page.getByRole('heading', { name: 'ChatGPT navigation fixture' }),
      ).toBeVisible();
      assert.equal(navigationType, 'document');
    } else
      await expect(
        page.getByRole('button', { name: 'Continue with ChatGPT' }),
      ).toHaveCount(0);
    assert.deepEqual(errors, []);
    await context.close();
    console.log(
      `PASS ${name}: sign-in, email confirmation, errors, reconnect, document navigation and layout`,
    );
  }
} finally {
  await browser.close();
}

import { chromium, webkit, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { createDeckFixture } from './fixtures.mjs';
const base = process.env.E2E_BASE || 'http://localhost:4310';
const shots = process.env.VOICE_SHOTS;
const SPEECH = 'drama-3';
const TOKEN = 'f'.repeat(48);

function wav(seconds, rate = 44100) {
  const samples = Math.round(seconds * rate),
    out = Buffer.alloc(44 + samples * 2);
  out.write('RIFF', 0);
  out.writeUInt32LE(36 + samples * 2, 4);
  out.write('WAVEfmt ', 8);
  out.writeUInt32LE(16, 16);
  out.writeUInt16LE(1, 20);
  out.writeUInt16LE(1, 22);
  out.writeUInt32LE(rate, 24);
  out.writeUInt32LE(rate * 2, 28);
  out.writeUInt16LE(2, 32);
  out.writeUInt16LE(16, 34);
  out.write('data', 36);
  out.writeUInt32LE(samples * 2, 40);
  for (let i = 0; i < samples; i++)
    out.writeInt16LE(Math.round(Math.sin(i / 20) * 8000), 44 + i * 2);
  return out;
}
const id = () =>
  [...crypto.getRandomValues(new Uint8Array(12))]
    .map((b) => b.toString(16).padStart(2, '0'))
    .join('');

// The voice routes as the server answers them, kept in memory.
function voiceServer() {
  const voices = [],
    scripts = new Map(),
    sent = [];
  const summary = (s) => ({
    id: s.id,
    title: s.title,
    voice: s.voice,
    lines: s.lines.length,
    updatedAt: s.updatedAt,
  });
  function handle(method, path, body) {
    sent.push([method, path, body]);
    if (method === 'GET' && path === 'voice')
      return {
        voices,
        scripts: [...scripts.values()].map(summary),
        passage: 'I build computers and film what happens.',
        wordTags: [
          'whisper',
          'emphasis',
          'soft',
          'fast',
          'slow',
          'stress',
          'forceful',
        ],
        sampleSeconds: [3, 60],
      };
    if (method === 'POST' && path === 'voice/voices') {
      const voice = {
        id: id(),
        name: body.name,
        transcript: body.transcript,
        consent: true,
        seconds: 4,
        createdAt: 1,
      };
      voices.push(voice);
      return voice;
    }
    if (method === 'POST' && path === 'voice/scripts') {
      const script = {
        id: id(),
        title: body.title,
        voice: body.voice,
        lines: body.text
          .split('\n')
          .map((t) => t.trim())
          .filter(Boolean)
          .map((text) => ({
            id: id(),
            text,
            direction: '',
            picked: null,
            takes: [],
          })),
        createdAt: 1,
        updatedAt: 1,
      };
      scripts.set(script.id, script);
      return script;
    }
    const [, scriptId, lineId, takeId] =
      path.match(
        /^voice\/scripts\/(\w{24})(?:\/lines\/(\w{24})(?:\/takes(?:\/(\w{24}))?)?)?/,
      ) || [];
    const script = scripts.get(scriptId);
    const line = script?.lines.find((l) => l.id === lineId);
    if (method === 'GET' && script && path.endsWith('/export')) {
      const missing = script.lines.findIndex(
        (l) => !l.takes.some((t) => t.state === 'ready'),
      );
      if (missing >= 0)
        return {
          status: 409,
          error: {
            message: `Line ${missing + 1} has no finished take. Render it, or remove the line from the script, then export again.`,
            code: 'take_missing',
          },
        };
      return { audio: wav(2) };
    }
    if (method === 'GET' && script) {
      for (const l of script.lines)
        for (const t of l.takes)
          if (t.state === 'rendering')
            Object.assign(t, { state: 'ready', seconds: 1.5 });
      return script;
    }
    if (method === 'PUT' && line) {
      Object.assign(line, body);
      return script;
    }
    if (method === 'POST' && line && path.endsWith('/takes')) {
      line.takes.push({
        id: id(),
        state: 'rendering',
        model: body.model,
        text: line.text,
        direction: line.direction,
        keep: body.keep ?? null,
        seconds: null,
        error: null,
        createdAt: 1,
      });
      return script;
    }
    if (method === 'DELETE' && line && takeId) {
      line.takes = line.takes.filter((t) => t.id !== takeId);
      return script;
    }
    if (
      method === 'GET' &&
      /^voice\/(takes\/\w{24}|voices\/\w{24}\/sample)$/.test(path)
    )
      return { audio: wav(1.5) };
    return {
      status: 404,
      error: { message: 'Fixture voice route not found.' },
    };
  }
  return { handle, sent, scripts, voices };
}

for (const phone of [false, true]) {
  const browser = await (phone ? webkit : chromium).launch(
    phone
      ? {}
      : {
          channel: 'chrome',
          args: [
            '--use-fake-ui-for-media-stream',
            '--use-fake-device-for-media-stream',
          ],
        },
  );
  try {
    const context = await browser.newContext({
      viewport: phone
        ? { width: 390, height: 844 }
        : { width: 1440, height: 1000 },
    });
    if (!phone)
      await context.grantPermissions(['microphone'], { origin: base });
    const page = await context.newPage();
    const fixture = createDeckFixture(),
      server = voiceServer(),
      errors = [],
      loads = [];
    fixture.state.models.push({
      ...fixture.profile,
      id: SPEECH,
      name: 'Drama 3',
      engine: 'sglang-omni',
      capabilities: { ...fixture.profile.capabilities, speech: true },
    });
    page.on('pageerror', (e) => errors.push(e.message));
    await page.route('**/api/deck/**', async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname.replace('/api/deck/', '');
      const body = request.postData()
        ? JSON.parse(request.postData())
        : undefined;
      if (path === 'models/load' && body?.model === SPEECH) {
        loads.push(body);
        if (!body.unloadChoice)
          return route.fulfill({
            status: 409,
            contentType: 'application/json',
            body: JSON.stringify({
              error: {
                message:
                  'Choose which loaded models to unload, then try again.',
                code: 'unload_required',
                memoryChoice: {
                  token: TOKEN,
                  model: SPEECH,
                  name: 'Drama 3',
                  requiredGiB: 78,
                  machines: [
                    { name: 'DGX Spark 1', availableGiB: 20, neededGiB: 58 },
                  ],
                  models: [
                    {
                      id: fixture.model,
                      name: 'Diagnostic model',
                      nodes: 1,
                      machine: 'head',
                      estimatedGiB: 60,
                    },
                  ],
                },
              },
            }),
          });
        fixture.state.running = [SPEECH];
        return route.fulfill({
          contentType: 'application/json',
          body: '{"ok":true}',
        });
      }
      if (!path.startsWith('voice')) return fixture.route(route);
      const answer = server.handle(request.method(), path, body);
      if (answer.audio)
        return route.fulfill({ contentType: 'audio/wav', body: answer.audio });
      return route.fulfill({
        status: answer.status || 200,
        contentType: 'application/json',
        body: JSON.stringify(answer.status ? { error: answer.error } : answer),
      });
    });
    await page.goto(base + '/?view=voice');
    await expect(
      page.getByRole('heading', { name: 'Voice', level: 1 }),
    ).toBeVisible();
    await expect(page.getByText('No saved voices yet.')).toBeVisible();
    await expect(page.getByText('No scripts yet.')).toBeVisible();
    await expect(
      page.getByText('Not loaded. Loading it may unload other models'),
    ).toBeVisible();
    if (phone) {
      const tabs = page
        .getByRole('navigation', { name: 'Destinations' })
        .getByRole('button');
      await expect(tabs).toHaveCount(8);
      await expect(tabs.filter({ hasText: 'Create' })).toHaveAttribute(
        'aria-current',
        'page',
      );
      await expect(
        page
          .getByRole('navigation', { name: 'Create' })
          .getByRole('button', { name: 'Voice' }),
      ).toHaveAttribute('aria-current', 'page');
      for (const tab of await tabs.all())
        assert(
          (await tab.boundingBox()).width >= 43.5,
          'phone tabs keep 44px targets',
        );
    } else {
      await expect(
        page.locator('.rail').getByRole('button', { name: 'Voice' }),
      ).toBeVisible();
    }
    if (shots)
      await page.screenshot({
        path: `${shots}/voice-empty-${phone ? 'phone' : 'desk'}.png`,
        fullPage: true,
      });

    await page.getByRole('button', { name: 'Load voice model' }).click();
    await expect(
      page.getByRole('heading', { name: 'Choose models to unload' }),
    ).toBeVisible();
    await page
      .getByRole('checkbox', { name: 'Unload Diagnostic model' })
      .click();
    await page
      .getByRole('button', { name: 'Unload selected and continue' })
      .click();
    await expect(page.getByText('Loaded and ready for takes.')).toBeVisible({
      timeout: 10000,
    });
    assert.deepEqual(loads.at(-1), {
      model: SPEECH,
      unloadChoice: { token: TOKEN, models: [fixture.model] },
    });

    await page.getByRole('button', { name: 'Add a voice' }).click();
    const dialog = page.getByRole('dialog', { name: 'Add a voice' });
    await dialog.getByLabel('Name').fill('My voice, studio mic');
    if (phone) {
      await dialog.locator('input[type=file]').setInputFiles({
        name: 'sample.wav',
        mimeType: 'audio/wav',
        buffer: wav(4),
      });
      await expect(dialog.getByText('4.0 s, mono, 44.1 kHz.')).toBeVisible();
      await dialog
        .getByLabel('What the sample says')
        .fill('I build computers and film what happens.');
    } else {
      await dialog.getByRole('button', { name: 'Record the passage' }).click();
      await expect(
        dialog.getByRole('button', { name: /Stop recording, 4 s/ }),
      ).toBeVisible({ timeout: 8000 });
      await dialog.getByRole('button', { name: /Stop recording/ }).click();
      await expect(dialog.getByText(/s, mono, 44\.1 kHz\./)).toBeVisible({
        timeout: 8000,
      });
      await expect(dialog.getByLabel('What the sample says')).toHaveValue(
        'I build computers and film what happens.',
      );
    }
    await expect(
      dialog.getByRole('button', { name: 'Save voice' }),
    ).toBeDisabled();
    await dialog.getByRole('checkbox').click();
    await dialog.getByRole('button', { name: 'Save voice' }).click();
    await expect(dialog).toBeHidden();
    const saved = server.sent.find(
      ([m, p]) => m === 'POST' && p === 'voice/voices',
    )[2];
    assert.equal(
      Buffer.from(saved.audio, 'base64').subarray(0, 4).toString(),
      'RIFF',
    );
    assert.equal(saved.consent, true);
    await expect(
      page.locator('.voice-list strong').filter({ hasText: 'My voice, studio mic' }),
    ).toBeVisible();

    await page.getByRole('button', { name: 'New script' }).click();
    await page.getByLabel('Title', { exact: true }).fill('Mini ITX intro');
    await page
      .getByLabel('Script', { exact: true })
      .fill('It is going to blow up.\nSecond line here.');
    await page.getByRole('button', { name: 'Create script' }).click();
    const first = page.getByRole('textbox', { name: 'Line 1' });
    await expect(first).toHaveValue('It is going to blow up.');
    await expect(
      page
        .locator('.voice-line')
        .first()
        .getByRole('button', { name: 'Emphasis' }),
    ).toBeHidden();
    await first.focus();
    await first.evaluate((field) => field.setSelectionRange(15, 19));
    await page
      .locator('.voice-line')
      .first()
      .getByRole('button', { name: 'Emphasis' })
      .click();
    await expect(first).toHaveValue(
      'It is going to <emphasis>blow</emphasis> up.',
    );
    await page
      .locator('.voice-line')
      .first()
      .getByLabel('Direction')
      .fill('excited, leaning in');
    await page
      .locator('.voice-line')
      .first()
      .getByRole('button', { name: 'Render take' })
      .click();
    await expect(
      page.getByRole('list', { name: 'Takes of line 1' }).locator('audio'),
    ).toHaveCount(1, { timeout: 10000 });
    const puts = server.sent.filter(([m]) => m === 'PUT').map(([, , b]) => b);
    assert(
      puts.some(
        (b) => b.text === 'It is going to <emphasis>blow</emphasis> up.',
      ),
    );
    assert(puts.some((b) => b.direction === 'excited, leaning in'));
    const takes = server.sent.filter(
      ([m, p]) => m === 'POST' && p.endsWith('/takes'),
    );
    assert.deepEqual(takes.at(-1)[2], { model: SPEECH });

    const takeList = page.getByRole('list', { name: 'Takes of line 1' });
    await takeList.getByRole('button', { name: 'Keep this delivery' }).click();
    await expect(
      page.getByText('The next take keeps the delivery of take 1.'),
    ).toBeVisible();
    await page
      .locator('.voice-line')
      .first()
      .getByRole('button', { name: 'Render another take' })
      .click();
    await expect(takeList.locator('audio')).toHaveCount(2, { timeout: 10000 });
    const firstTake = [...server.scripts.values()][0].lines[0].takes[0].id;
    assert.deepEqual(
      server.sent
        .filter(([m, p]) => m === 'POST' && p.endsWith('/takes'))
        .at(-1)[2],
      { model: SPEECH, keep: firstTake },
    );
    await expect(
      takeList.getByText('Kept the delivery of take 1.'),
    ).toBeVisible();
    await takeList
      .getByRole('button', { name: 'Use this take' })
      .last()
      .click();
    await expect(
      takeList.getByRole('button', { name: 'Chosen' }),
    ).toBeVisible();

    await page.getByRole('button', { name: 'Export script audio' }).click();
    await expect(page.getByText('Line 2 has no finished take.')).toBeVisible();
    if (shots)
      await page.screenshot({
        path: `${shots}/voice-script-${phone ? 'phone' : 'desk'}.png`,
        fullPage: true,
      });
    assert.deepEqual(errors, []);
    console.log(`voice ${phone ? 'phone' : 'desk'}: passed`);
  } finally {
    await browser.close();
  }
}

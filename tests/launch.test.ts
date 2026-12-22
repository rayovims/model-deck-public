import test from 'node:test';
import assert from 'node:assert/strict';
import { browserSystem, launchCommand, modelDeckLaunch } from '../lib/launch';

void test('launch command installs the CLI from the gateway origin and runs it', () => {
  assert.equal(
    launchCommand('http://192.0.2.10:9292/v1', 'codex', 'gpt-oss-120b', 'unix'),
    'curl -fsS --create-dirs -o ~/.local/bin/model-deck' +
      ' http://192.0.2.10:9292/model-deck/cli' +
      ' && chmod +x ~/.local/bin/model-deck' +
      ' && ~/.local/bin/model-deck launch codex --model gpt-oss-120b',
  );
});
void test('only a trailing /v1 is removed from the API base', () => {
  for (const system of ['unix', 'windows'] as const) {
    assert.ok(
      launchCommand(
        'http://lan.example:9292/v1',
        'claude',
        'm',
        system,
      )?.includes(' http://lan.example:9292/model-deck/cli '),
    );
    assert.ok(
      launchCommand('http://v1.example:9292', 'claude', 'm', system)?.includes(
        ' http://v1.example:9292/model-deck/cli ',
      ),
    );
  }
});
void test('model ids outside the safe set are single-quoted for the shell', () => {
  assert.equal(
    modelDeckLaunch('opencode', 'Qwen3.6-35B_A3B', 'unix'),
    'model-deck launch opencode --model Qwen3.6-35B_A3B',
  );
  assert.equal(
    modelDeckLaunch('chatgpt', 'org/model:q4', 'unix'),
    "model-deck launch chatgpt --model 'org/model:q4'",
  );
  assert.equal(
    modelDeckLaunch('claude', "it's $HOME", 'unix'),
    "model-deck launch claude --model 'it'\\''s $HOME'",
  );
});
void test('the Windows command downloads the CLI into ~/.model-deck and runs it with Python', () => {
  assert.equal(
    launchCommand(
      'http://192.0.2.10:9292/v1',
      'claude',
      'gpt-oss-120b',
      'windows',
    ),
    'New-Item -ItemType Directory -Force $HOME\\.model-deck | Out-Null;' +
      ' Invoke-WebRequest -UseBasicParsing' +
      ' http://192.0.2.10:9292/model-deck/cli' +
      ' -OutFile $HOME\\.model-deck\\model-deck.py;' +
      ' python $HOME\\.model-deck\\model-deck.py launch claude --model gpt-oss-120b',
  );
});
void test('the Windows rerun line runs the downloaded script', () => {
  assert.equal(
    modelDeckLaunch('opencode', 'Qwen3.6-35B_A3B', 'windows'),
    'python $HOME\\.model-deck\\model-deck.py launch opencode --model Qwen3.6-35B_A3B',
  );
  assert.ok(
    launchCommand(
      'http://192.0.2.10:9292/v1',
      'codex',
      'm',
      'windows',
    )?.endsWith('; ' + modelDeckLaunch('codex', 'm', 'windows')),
  );
});
void test('model ids outside the safe set are single-quoted for PowerShell', () => {
  assert.equal(
    modelDeckLaunch('codex', 'org/model:q4', 'windows'),
    "python $HOME\\.model-deck\\model-deck.py launch codex --model 'org/model:q4'",
  );
  assert.equal(
    modelDeckLaunch('claude', "it's $HOME", 'windows'),
    "python $HOME\\.model-deck\\model-deck.py launch claude --model 'it''s $HOME'",
  );
  assert.equal(
    modelDeckLaunch('claude', '', 'windows'),
    "python $HOME\\.model-deck\\model-deck.py launch claude --model ''",
  );
});
void test('the ChatGPT app has a Mac command and none for Windows', () => {
  assert.equal(
    launchCommand('http://192.0.2.10:9292/v1', 'chatgpt', 'm', 'windows'),
    null,
  );
  assert.ok(
    launchCommand(
      'http://192.0.2.10:9292/v1',
      'chatgpt',
      'm',
      'unix',
    )?.endsWith(' && ~/.local/bin/model-deck launch chatgpt --model m'),
  );
});
void test('the browser picks Windows only when it reports Windows', () => {
  const windows =
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36';
  const mac =
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15';
  const linux =
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36';
  assert.equal(browserSystem(windows, 'Win32'), 'windows');
  assert.equal(browserSystem(windows, ''), 'windows');
  assert.equal(browserSystem('Mozilla/5.0', 'Win32'), 'windows');
  assert.equal(browserSystem(mac, 'MacIntel'), 'unix');
  assert.equal(browserSystem(linux, 'Linux x86_64'), 'unix');
  assert.equal(browserSystem('Darwin', 'darwin'), 'unix');
});

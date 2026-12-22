export const LAUNCH_APPS = [
  { value: 'chatgpt', label: 'ChatGPT app' },
  { value: 'claude', label: 'Claude Code' },
  { value: 'codex', label: 'Codex CLI' },
  { value: 'opencode', label: 'OpenCode' },
] as const;

export type LaunchApp = (typeof LAUNCH_APPS)[number]['value'];

export const LAUNCH_SYSTEMS = [
  { value: 'unix', label: 'Mac or Linux' },
  { value: 'windows', label: 'Windows' },
] as const;

export type LaunchSystem = (typeof LAUNCH_SYSTEMS)[number]['value'];

export function browserSystem(
  userAgent: string,
  platform: string,
): LaunchSystem {
  return userAgent.includes('Win') || platform.includes('Win')
    ? 'windows'
    : 'unix';
}

function shellWord(text: string) {
  return /^[A-Za-z0-9._-]+$/.test(text)
    ? text
    : "'" + text.replaceAll("'", "'\\''") + "'";
}

function powerShellWord(text: string) {
  return /^[A-Za-z0-9._-]+$/.test(text)
    ? text
    : "'" + text.replaceAll("'", "''") + "'";
}

export function modelDeckLaunch(
  app: LaunchApp,
  modelId: string,
  system: LaunchSystem,
) {
  return system === 'windows'
    ? `python $HOME\\.model-deck\\model-deck.py launch ${app} --model ${powerShellWord(modelId)}`
    : `model-deck launch ${app} --model ${shellWord(modelId)}`;
}

// Null when the app cannot be set up from that system: the ChatGPT app setup
// edits its macOS install.
export function launchCommand(
  apiBase: string,
  app: LaunchApp,
  modelId: string,
  system: LaunchSystem,
) {
  const origin = apiBase.replace(/\/v1$/, '');
  if (system === 'unix') {
    return (
      `curl -fsS --create-dirs -o ~/.local/bin/model-deck ${origin}/model-deck/cli` +
      ` && chmod +x ~/.local/bin/model-deck` +
      ` && ~/.local/bin/${modelDeckLaunch(app, modelId, system)}`
    );
  }
  if (app === 'chatgpt') return null;
  return (
    `New-Item -ItemType Directory -Force $HOME\\.model-deck | Out-Null` +
    `; Invoke-WebRequest -UseBasicParsing ${origin}/model-deck/cli -OutFile $HOME\\.model-deck\\model-deck.py` +
    `; ${modelDeckLaunch(app, modelId, system)}`
  );
}

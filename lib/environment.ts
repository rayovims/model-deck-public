// Existing installations can retain their runtime bindings while upgrading.
// An explicitly configured Ownlight value, including an empty one, wins.
export function ownlightEnvironment(values: Record<string, unknown>) {
  const result = { ...values };
  for (const [key, value] of Object.entries(values)) {
    if (!key.startsWith('MODEL_DECK_')) continue;
    const renamed = key.replace('MODEL_DECK_', 'OWNLIGHT_');
    if (!(renamed in result)) result[renamed] = value;
  }
  return result;
}

export function bridgePrefix(values: Record<string, unknown>) {
  const path = values.OWNLIGHT_BRIDGE_PATH;
  if (path === '/bridge/model-deck' || path === '/bridge/ownlight') return path;
  // An older binding set still points at the older server API.
  return !('OWNLIGHT_BRIDGE_URL' in values) && 'MODEL_DECK_BRIDGE_URL' in values
    ? '/bridge/model-deck'
    : '/bridge/ownlight';
}

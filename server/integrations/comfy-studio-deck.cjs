// Server-side adapter. Credentials never enter the Studio browser or ComfyUI.
// oxlint-disable-next-line typescript/no-require-imports -- Installed in the CommonJS Studio server.
const { randomUUID } = require('node:crypto');

function createBridge({ url, key, backends }, transport = fetch) {
  const managed = (id) => backends.get(id)?.modelDeckInstance;
  function target(id, action) {
    const instance = managed(id);
    if (!instance || !/^[a-z0-9][a-z0-9-]{1,63}$/.test(instance))
      throw new Error('Configure this backend’s Model Deck instance.');
    if (!url || !key)
      throw new Error('Model Deck connection is not configured.');
    return `${url.replace(/\/+$/, '')}/images/instances/${instance}/${action}`;
  }
  function request(id, action, body = {}) {
    return {
      url: target(id, action),
      options: {
        method: 'POST',
        redirect: 'manual',
        headers: {
          Authorization: `Bearer ${key}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(body),
      },
    };
  }
  function route(address, options = {}) {
    if (options.method !== 'POST') return null;
    for (const backend of backends.values()) {
      if (!managed(backend.id)) continue;
      const base = backend.comfyUrl?.replace(/\/+$/, '');
      if (address === base + '/prompt') {
        const body = JSON.parse(options.body);
        return request(backend.id, 'submit', {
          prompt: body.prompt,
          prompt_id: body.prompt_id || randomUUID(),
          client_id: body.client_id,
        });
      }
      if (address === base + '/free') return request(backend.id, 'free');
    }
    return null;
  }
  async function control(id, action) {
    if (!['start', 'stop', 'free'].includes(action))
      throw new Error('Unsupported service action.');
    const delegated = request(id, action);
    const response = await transport(delegated.url, {
      ...delegated.options,
      signal: AbortSignal.timeout(25000),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(
        body.error?.message ||
          `Model Deck refused ${action} (${response.status}).`,
      );
    }
    return response.json();
  }
  return { managed, route, control };
}

module.exports = { createBridge };

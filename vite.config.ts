import tailwindcss from '@tailwindcss/postcss';
import type { IncomingMessage } from 'node:http';
import vinext from 'vinext';
import { defineConfig, type Plugin } from 'vite';
import hostingConfig from './hosting.config.json';

const d1 = 'DB';
const r2 = null;

// macOS Seatbelt blocks FSEvents, so Codex previews need polling for HMR.
const isCodexSeatbeltSandbox = process.env.CODEX_SANDBOX === 'seatbelt';

const LOOPBACK_HEADER = 'x-ownlight-loopback';
const LOOPBACK_ADDRESSES = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1']);

function removeHeaders(
  request: IncomingMessage,
  isRemoved: (name: string) => boolean,
) {
  for (const name of Object.keys(request.headers))
    if (isRemoved(name)) delete request.headers[name];
  for (let index = request.rawHeaders.length - 2; index >= 0; index -= 2)
    if (isRemoved(request.rawHeaders[index].toLowerCase()))
      request.rawHeaders.splice(index, 2);
}

const isLoopbackHeader = (name: string) => name === LOOPBACK_HEADER;

const isIdentityHeader = (name: string) =>
  isLoopbackHeader(name) || name.startsWith('oai-authenticated-user-');

// Marks dev-server requests whose peer is this machine for the local owner in
// app/chatgpt-auth.ts, in headers and in the rawHeaders Cloudflare forwards.
// Upgrades skip middleware, so a listener ahead of Cloudflare's strips the mark
// and every oai-authenticated-user-* header before the Worker sees them.
const loopbackPeer: Plugin = {
  name: 'ownlight-loopback-peer',
  configureServer(server) {
    server.middlewares.use((request, _response, next) => {
      removeHeaders(request, isLoopbackHeader);
      if (LOOPBACK_ADDRESSES.has(request.socket.remoteAddress ?? '')) {
        request.headers[LOOPBACK_HEADER] = '1';
        request.rawHeaders.push(LOOPBACK_HEADER, '1');
      }
      next();
    });
    server.httpServer?.prependListener('upgrade', (request: IncomingMessage) =>
      removeHeaders(request, isIdentityHeader),
    );
  },
};

const localBindingConfig = {
  name: 'ownlight',
  main: 'vinext/server/fetch-handler',
  compatibility_flags: ['nodejs_compat'],
  d1_databases: d1
    ? [
        {
          binding: d1,
          database_name: hostingConfig.databaseName,
          database_id: hostingConfig.databaseId,
        },
      ]
    : [],
  r2_buckets: r2
    ? [
        {
          binding: r2,
          bucket_name: 'site-creator-r2',
        },
      ]
    : [],
};

export default defineConfig(async () => {
  // Keep Wrangler and Miniflare state project-local. These are non-secret tool
  // settings; application environment belongs in ignored `.env*` files.
  process.env.WRANGLER_WRITE_LOGS ??= 'false';
  process.env.WRANGLER_LOG_PATH ??= '.wrangler/logs';
  process.env.MINIFLARE_REGISTRY_PATH ??= '.wrangler/registry';

  // Wrangler snapshots its log path while the Cloudflare plugin is imported.
  const { cloudflare } = await import('@cloudflare/vite-plugin');

  return {
    css: { postcss: { plugins: [tailwindcss()] } },
    server: isCodexSeatbeltSandbox
      ? { watch: { useFsEvents: false, usePolling: true } }
      : undefined,
    plugins: [
      vinext(),
      loopbackPeer,
      cloudflare({
        viteEnvironment: { name: 'rsc', childEnvironments: ['ssr'] },
        config: localBindingConfig,
      }),
    ],
  };
});

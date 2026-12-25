import tailwindcss from '@tailwindcss/postcss';
import vinext from 'vinext';
import { defineConfig, type Plugin } from 'vite';

// macOS Seatbelt blocks FSEvents, so Codex previews need polling for HMR.
const isCodexSeatbeltSandbox = process.env.CODEX_SANDBOX === 'seatbelt';

const LOOPBACK_HEADER = 'x-model-deck-loopback';
const LOOPBACK_ADDRESSES = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1']);

// Tells lib/auth-runtime.ts that a dev-server request came from this machine.
// Whatever the client sent under that name is removed first, in both header
// lists because vinext may read either.
const loopbackPeer: Plugin = {
  name: 'model-deck-loopback-peer',
  configureServer(server) {
    server.middlewares.use((request, _response, next) => {
      delete request.headers[LOOPBACK_HEADER];
      for (let index = request.rawHeaders.length - 2; index >= 0; index -= 2)
        if (request.rawHeaders[index].toLowerCase() === LOOPBACK_HEADER)
          request.rawHeaders.splice(index, 2);
      if (LOOPBACK_ADDRESSES.has(request.socket.remoteAddress ?? '')) {
        request.headers[LOOPBACK_HEADER] = '1';
        request.rawHeaders.push(LOOPBACK_HEADER, '1');
      }
      next();
    });
  },
};

export default defineConfig({
  css: { postcss: { plugins: [tailwindcss()] } },
  server: isCodexSeatbeltSandbox
    ? { watch: { useFsEvents: false, usePolling: true } }
    : undefined,
  // Minifying inlines vinext's followHostSignal, so its abort listener holds
  // the request it was written to release. Node then never frees an API
  // request, and the container runs out of memory within an hour or so.
  environments: { rsc: { build: { minify: false } } },
  plugins: [vinext(), loopbackPeer],
});

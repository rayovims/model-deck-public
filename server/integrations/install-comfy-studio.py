"""Install the server-side adapter into the existing Studio source, with backup.

Usage: python3 install-comfy-studio.py /path/to/comfy-studio
Only server.js and the new adapter module are touched. Configuration is separate.
"""
from pathlib import Path
import shutil
import sys
import time

root = Path(sys.argv[1]).resolve()
source = root / "server.js"
text = source.read_text()
if "const deckBridge =" in text:
    raise SystemExit("Adapter is already installed; review before updating.")

def replace(old, new, count=1):
    global text
    if text.count(old) != count:
        raise SystemExit("Studio source changed; no files written. Review adapter insertion: " + old[:80])
    text = text.replace(old, new)

replace("const BACKENDS = new Map(normalizeBackends(CONFIG).map((b) => [b.id, b]));", """const BACKENDS = new Map(normalizeBackends(CONFIG).map((b) => [b.id, b]));
const deckBridge = require('./lib/model-deck.cjs').createBridge({
  url: process.env.MODEL_DECK_URL,
  key: process.env.MODEL_DECK_API_KEY,
  backends: BACKENDS,
});""")
replace("async function fetchWithTimeout(url, opts = {}, ms = 2000) {", """async function fetchWithTimeout(url, opts = {}, ms = 2000) {
  const delegated = deckBridge.route(url, opts);
  if (delegated) { url = delegated.url; opts = delegated.options; }""")
replace("function bringUpRemote(backend) {", """function bringUpRemote(backend) {
  if (backend && deckBridge.managed(backend.id)) {
    const existing = remoteBringups.get(backend.id);
    if (existing) return existing;
    const pending = (async () => {
      try {
        if (!(await ping(backend.comfyUrl))) {
          setBackendState(backend.id, 'starting', 'Starting through Model Deck');
          await deckBridge.control(backend.id, 'start');
        }
        const deadline = Date.now() + 180000;
        while (Date.now() < deadline) {
          if (await ping(backend.comfyUrl)) {
            setBackendState(backend.id, 'ready', '');
            connectBackendWs(backend.id);
            return true;
          }
          await sleep(3000);
        }
        throw new Error('ComfyUI did not become reachable. Check Images in Model Deck.');
      } catch (error) {
        setBackendState(backend.id, 'error', error.message);
        return false;
      } finally { remoteBringups.delete(backend.id); }
    })();
    remoteBringups.set(backend.id, pending);
    return pending;
  }""")
replace("async function stopRemoteComfy(backend) {", """async function stopRemoteComfy(backend) {
  if (backend && deckBridge.managed(backend.id)) {
    await deckBridge.control(backend.id, 'stop');
    setBackendState(backend.id, 'idle', '');
    return true;
  }""")
replace("function startComfyProcess(cfg) {", """async function startComfyProcess(cfg) {
  if (deckBridge.managed(LOCAL_ID)) return deckBridge.control(LOCAL_ID, 'start');""")
replace("startComfyProcess(cfg);", "await startComfyProcess(cfg);", 3)
replace("async function stopComfyProcess() {", """async function stopComfyProcess() {
  if (deckBridge.managed(LOCAL_ID)) {
    await deckBridge.control(LOCAL_ID, 'stop');
    return 1;
  }""")
replace("app.post('/api/comfy/start', async (req, res) => {", """// Mapped controls must fail closed when the owner API refuses admission.
app.post(['/api/comfy/start', '/api/comfy/stop', '/api/comfy/restart'], async (req, res, next) => {
  if (!deckBridge.managed(selectedBackend)) return next();
  const backend = selectedBackend;
  const action = req.path.split('/').pop();
  try {
    if (action === 'restart') {
      await deckBridge.control(backend, 'stop');
      await waitComfyDown(backendBaseUrl(backend), 20000);
      await deckBridge.control(backend, 'start');
    } else { await deckBridge.control(backend, action); }
    res.json({ ok: true, managedBy: 'Model Deck' });
  } catch (error) { res.status(409).json({ error: error.message }); }
});

app.post('/api/comfy/start', async (req, res) => {""")

backup = source.with_name("server.js.before-model-deck-" + str(int(time.time())))
shutil.copy2(source, backup)
shutil.copy2(Path(__file__).with_name("comfy-studio-deck.cjs"), root / "lib" / "model-deck.cjs")
source.write_text(text)
print("Installed adapter; previous source preserved at", backup)

import { chromium, expect } from '@playwright/test';
import assert from 'node:assert/strict';
import { createDeckFixture } from './fixtures.mjs';

const base = process.env.E2E_BASE || 'http://localhost:4310';
const browser = await chromium.launch({ headless: true, channel: 'chrome' });
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
  });
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], {
    origin: new URL(base).origin,
  });
  const page = await context.newPage(),
    fixture = createDeckFixture(),
    errors = [];
  const { state, profile } = fixture;
  const macModel = {
    ...profile,
    id: 'deck-mac-fixture',
    name: 'Fixture MLX model (M3 Ultra)',
    machine: 'm3-ultra',
    engine: 'mlx',
    format: 'MLX',
  };
  const pairModel = {
    ...profile,
    id: 'fixture-pair',
    name: 'Fixture pair model (2 Sparks)',
    nodes: 2,
  };
  state.models.push(macModel, pairModel);
  const pc = {
    id: 'dual-5090',
    name: 'Dual RTX 5090 desktop',
    label: 'Dual 5090',
    kind: 'windows-pc',
    role: 'standalone',
    group: null,
    standalone: true,
    engines: ['llama.cpp'],
    online: true,
    memoryTotalGiB: 127.6,
    memoryAvailableGiB: 103.8,
    systemMemoryTotalGiB: 64,
    systemMemoryAvailableGiB: 50,
    gpuMemoryTotalGiB: 63.6,
    gpuMemoryUsedGiB: 9.8,
    gpuUtilization: 52,
    temperature: 50,
    powerWatts: 61,
    power: { control: true, state: 'awake', since: 0 },
  };
  state.machines.push(pc);
  state.disks.push({
    id: pc.id,
    name: pc.name,
    online: true,
    total: 2e12,
    free: 1e12,
    reserved: 0,
  });
  state.lanes.push({
    id: pc.id,
    machines: [pc.id],
    activeRequests: 0,
    queuedRequests: 0,
    held: false,
    operation: null,
    model: null,
  });
  const pcModel = {
    ...profile,
    id: 'fixture-pc-model',
    name: 'Fixture PC model',
    machine: pc.id,
    engine: 'llama.cpp',
  };
  state.models.push(pcModel);
  state.running = [macModel.id, pcModel.id];
  page.on('pageerror', (error) => errors.push(error.message));
  await page.route('**/api/deck/**', fixture.route);
  await page.goto(base + '/?view=library');

  const sidebar = page.locator('.sidebar-machines');
  const pair = sidebar.locator('.machine-group', {
    hasText: 'DGX Spark pair',
  });
  const macRow = sidebar.getByRole('button', { name: /Mac Studio M3 Ultra/ });
  await expect(pair.getByRole('button', { name: /DGX Spark 1/ })).toBeVisible();
  await expect(pair.getByRole('button', { name: /DGX Spark 2/ })).toBeVisible();
  await expect(pair.getByRole('button', { name: /Mac Studio/ })).toHaveCount(0);
  await expect(macRow).toContainText('230 GiB free of 256');
  await expect(macRow.locator('.machine-models')).toHaveText(
    'Fixture MLX model',
  );
  await expect(
    pair.getByRole('button', { name: /DGX Spark 1/ }),
  ).not.toContainText('Fixture');
  console.log('PASS sidebar groups the Spark pair and lists the Mac');

  await page.setViewportSize({ width: 1440, height: 600 });
  await macRow.scrollIntoViewIfNeeded();
  const footer = await page
    .locator('[data-slot="sidebar-footer"]')
    .boundingBox();
  const last = await macRow.boundingBox();
  assert.ok(
    last.y + last.height <= footer.y + 1,
    'the last machine row is hidden behind the sidebar footer at 600px',
  );
  await page.setViewportSize({ width: 1440, height: 1000 });
  console.log('PASS the machine list scrolls inside a short sidebar');

  await macRow.click();
  await expect(page).toHaveURL(/view=machines/);
  await expect(
    page.getByRole('heading', { name: 'Machines', level: 1 }),
  ).toBeVisible();
  await expect(page.locator('.machines-title p')).toContainText(
    '4 machines online, 2 models loaded, nothing in flight.',
  );
  // The fleet is one row of tiles; the sidebar's machine opens its panel.
  const fleetTabs = page.getByRole('tablist', { name: 'Fleet' });
  await expect(fleetTabs.getByRole('tab')).toHaveCount(4);
  await expect(
    fleetTabs.getByRole('tab', { name: /^M3 Ultra/ }),
  ).toHaveAttribute('aria-selected', 'true');
  const mac = page.locator('#machine-m3-ultra');
  await expect(mac).toBeInViewport();
  await expect(
    mac.getByRole('heading', { name: 'M3 Ultra', exact: true }),
  ).toBeVisible();
  await expect(
    mac.getByRole('button', { name: 'Open chat with Fixture MLX model' }),
  ).toBeVisible();
  await expect(mac).not.toContainText('(M3 Ultra)');
  await expect(mac).not.toContainText('Fixture pair model');
  await expect(mac.getByRole('button', { name: 'Put to sleep' })).toHaveCount(
    0,
  );
  // An older helper on a Mac sends memory only; a newer one what a PC sends.
  await expect(mac.locator('.fleet-facts')).not.toContainText('GPU load');
  const macReading = state.machines.find((m) => m.id === 'm3-ultra');
  Object.assign(macReading, {
    gpuUtilization: 63,
    temperature: 58,
    powerWatts: 142,
  });
  const fact = (name) =>
    mac.locator('.fleet-facts > *', { hasText: new RegExp('^' + name) });
  await expect(fact('GPU load')).toContainText('63%');
  await expect(fact('Temperature')).toContainText('58 °C');
  await expect(fact('Power')).toContainText('142 W');
  await expect(fleetTabs.getByRole('tab', { name: /^M3 Ultra/ })).toContainText(
    '63% GPU, 58 °C, 142 W',
  );
  console.log(
    'PASS a Mac shows its power, use and temperature once it reads them',
  );
  await fleetTabs.getByRole('tab', { name: /^Spark 2 / }).click();
  const sparkTwo = page.locator('#machine-worker');
  await expect(sparkTwo).toContainText('Pairs with Spark 1');
  await expect(sparkTwo).toContainText('Models that need both machines');
  await expect(sparkTwo).toContainText('Fixture pair model');
  await expect(sparkTwo).not.toContainText('Diagnostic model');
  await fleetTabs.getByRole('tab', { name: /^Spark 1 / }).click();
  const sparkOne = page.locator('#machine-head');
  await expect(sparkOne).toContainText('200 Gb/s');
  await expect(sparkOne).toContainText('Models on Spark 1');
  await expect(sparkOne).toContainText('Fixture pair model');
  await expect(sparkOne).toContainText('Diagnostic model');
  await expect(sparkOne).toContainText('Requests on Spark 1');
  console.log('PASS each machine reads its own profiles, the pair from both');

  await fleetTabs.getByRole('tab', { name: /^Dual 5090/ }).click();
  const pcSection = page.locator('#machine-dual-5090');
  await expect(pcSection).toContainText('Windows PC, online');
  await expect(pcSection).toContainText('Runs llama.cpp models.');
  await expect(pcSection.locator('.fleet-memory')).toContainText('54 GiB free');
  await expect(pcSection.locator('.fleet-memory')).toContainText(
    'of 64 GiB GPU memory, 10 GiB in use',
  );
  await expect(pcSection.locator('.fleet-facts')).toContainText(
    '50 GiB free of 64 GiB',
  );
  await expect(pcSection.locator('.fleet-facts')).toContainText(
    '104 GiB free of 128 GiB',
  );
  await expect(
    sidebar.getByRole('button', { name: /Dual RTX 5090 desktop/ }),
  ).toContainText('54 GiB free of 64');
  // Sleeping a machine that holds a loaded model asks first, and Keep it awake holds.
  await pcSection.getByRole('button', { name: 'Put to sleep' }).click();
  const sleepAsk = page.getByRole('alertdialog');
  await expect(sleepAsk).toContainText('Put Dual 5090 to sleep?');
  await expect(sleepAsk).toContainText('Fixture PC model');
  await sleepAsk
    .getByRole('button', { name: 'Keep it awake', exact: true })
    .click();
  await expect(sleepAsk).toBeHidden();
  await expect(pcSection).not.toContainText('Going to sleep.');
  await pcSection.getByRole('button', { name: 'Put to sleep' }).click();
  await sleepAsk
    .getByRole('button', { name: 'Put to sleep', exact: true })
    .click();
  await expect(pcSection).toContainText('Going to sleep.', { timeout: 10000 });
  await expect(pcSection).toContainText('Dual 5090 is asleep', {
    timeout: 10000,
  });
  await expect(
    sidebar.getByRole('button', { name: /Dual RTX 5090 desktop/ }),
  ).toContainText('Asleep');
  await pcSection.getByRole('button', { name: 'Wake up' }).click();
  await expect(pcSection).toContainText('Waking Dual 5090', { timeout: 10000 });
  await expect(
    pcSection.getByRole('button', { name: 'Put to sleep' }),
  ).toBeVisible({ timeout: 10000 });
  console.log('PASS the PC sleeps and wakes from its section');

  // Add a machine opens as a dialog once the guard reports a registry.
  const addButton = page.getByRole('button', { name: 'Add a machine' });
  await expect(addButton).toHaveCount(0);
  state.machineRegistry = 'file';
  await expect(addButton).toBeVisible();
  await addButton.click();
  const add = page.locator('#add-machine');
  await expect(
    add.getByRole('heading', { name: 'Add a machine' }),
  ).toBeVisible();
  const field = (name) => add.getByRole('textbox', { name, exact: true });
  await field('Machine name').fill('Mac Studio M4 Max');
  const label = field('Short label');
  await label.fill('Spark 1');
  await label.blur();
  await expect(
    add.getByText('DGX Spark 1 already uses this label.'),
  ).toBeVisible();
  await label.fill('M4 Max');
  await expect(add.getByText('Machine id: m4-max')).toBeVisible();
  const ssh = field('SSH address');
  await ssh.fill('not an address');
  await ssh.blur();
  await expect(
    add.getByText('Enter the SSH address as user@host.'),
  ).toBeVisible();
  const copy = add.getByRole('button', { name: 'Copy registry entry' });
  await expect(copy).toHaveCount(0);
  await ssh.fill('owner@mac-studio.local');
  const swap = field('llama-swap URL');
  await swap.fill('http://mac-studio.local:9293/v1');
  await swap.blur();
  await expect(add.getByText('Remove /v1 after the port.')).toBeVisible();
  await swap.fill('http://mac-studio.local:9293');
  await field('Python for MLX').fill('/Users/owner/mlx-env/bin/python3');
  const expected = {
    id: 'm4-max',
    name: 'Mac Studio M4 Max',
    label: 'M4 Max',
    kind: 'mac-studio',
    role: 'standalone',
    ssh: 'owner@mac-studio.local',
    swapUrl: 'http://mac-studio.local:9293',
    python: '/Users/owner/mlx-env/bin/python3',
    home: '/Users/owner',
  };
  await expect(copy).toBeVisible();
  assert.deepEqual(
    JSON.parse(await add.locator('pre').textContent()),
    expected,
  );
  await copy.click();
  await expect(copy).toContainText('Copied');
  assert.deepEqual(
    JSON.parse(await page.evaluate(() => navigator.clipboard.readText())),
    expected,
  );
  console.log('PASS Add a machine follows the registry and copies the entry');

  await add.getByRole('combobox', { name: 'Machine kind' }).click();
  await page.getByRole('option', { name: 'Windows PC' }).click();
  await expect(field('Python for MLX')).toHaveCount(0);
  await field('Python on the PC').fill(
    'C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe',
  );
  const home = field('Home folder');
  await home.fill('C:\\Users\\owner');
  await home.blur();
  await expect(
    add.getByText(/absolute Windows path with forward slashes/),
  ).toBeVisible();
  await home.fill('C:/Users/owner');
  await field('Model storage folder').fill('D:/model-deck/models');
  await field('Wake-on-LAN MAC address').fill('00-00-5E-00-53-01');
  await field('Network broadcast address').fill('192.168.1.255');
  await expect(copy).toBeVisible();
  assert.deepEqual(JSON.parse(await add.locator('pre').textContent()), {
    id: 'm4-max',
    name: 'Mac Studio M4 Max',
    label: 'M4 Max',
    kind: 'windows-pc',
    role: 'standalone',
    ssh: 'owner@mac-studio.local',
    swapUrl: 'http://mac-studio.local:9293',
    python: 'C:/Users/owner/AppData/Local/Programs/Python/Python312/python.exe',
    home: 'C:/Users/owner',
    models: 'D:/model-deck/models',
    power: { mac: '00:00:5e:00:53:01', broadcast: '192.168.1.255' },
  });
  console.log(
    'PASS Add a machine produces a Windows PC entry with power control',
  );
  await page.keyboard.press('Escape');
  await expect(add).toHaveCount(0);

  state.artifacts.push({
    ...fixture.artifact(),
    id: 'c'.repeat(24),
    name: 'PC-only GGUF',
    destinations: ['dual-5090'],
  });
  state.artifacts.push({
    ...fixture.artifact(),
    id: 'd'.repeat(24),
    name: 'Mac-only GGUF',
    destinations: ['m3-ultra'],
  });
  await page.getByRole('button', { name: 'Library', exact: true }).click();
  await page.getByRole('tab', { name: /Downloaded files/ }).click();
  const pcCopy = page.locator('.artifact', { hasText: 'PC-only GGUF' });
  const createOnPc = pcCopy.getByRole('button', {
    name: 'Create profile',
    exact: true,
  });
  await expect(createOnPc).toBeEnabled();
  await createOnPc.click();
  await expect(page.getByRole('dialog')).toContainText(
    'This llama.cpp profile runs on Dual 5090',
  );
  await expect(
    page.getByRole('button', { name: 'Compute maximum settings' }),
  ).toBeDisabled();
  await page.keyboard.press('Escape');
  const macCopy = page.locator('.artifact', { hasText: 'Mac-only GGUF' });
  const createOnMac = macCopy.getByRole('button', {
    name: 'Create profile',
    exact: true,
  });
  await expect(createOnMac).toBeEnabled();
  await createOnMac.click();
  await expect(page.getByRole('dialog')).toContainText(
    'This llama.cpp profile runs on the M3 Ultra',
  );
  await expect(
    page.getByRole('button', { name: 'Compute maximum settings' }),
  ).toBeDisabled();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Machines', exact: true }).click();
  await fleetTabs.getByRole('tab', { name: /^Dual 5090/ }).click();
  await expect(page.locator('#machine-dual-5090')).toBeVisible();
  console.log(
    'PASS a copy held only by the PC or the Mac gets a llama.cpp profile there',
  );

  await page.setViewportSize({ width: 400, height: 860 });
  // The phone shell carries no fleet list: the tab bar is the only navigation.
  await expect(
    page.getByRole('button', { name: 'Toggle Sidebar' }),
  ).toHaveCount(0);
  const tabs = page.getByRole('navigation', { name: 'Destinations' });
  const overflow = () =>
    page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
  await expect.poll(overflow).toBeLessThanOrEqual(1);
  for (const right of await page
    .locator('.fleet-tile, .fleet-detail, .registry-entry')
    .evaluateAll((sections) =>
      sections.map((s) => s.getBoundingClientRect().right),
    ))
    assert.ok(right <= 401, 'a machines section overflows at 400px');
  await tabs.getByRole('button', { name: 'Library', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: 'Library', exact: true }),
  ).toBeVisible();
  await tabs.getByRole('button', { name: 'Machines', exact: true }).click();
  await fleetTabs.getByRole('tab', { name: /^Spark 2 / }).click();
  const worker = page.locator('#machine-worker');
  await expect(worker).toBeVisible();
  await worker.scrollIntoViewIfNeeded();
  await expect(worker).toBeInViewport();
  await expect.poll(overflow).toBeLessThanOrEqual(1);
  console.log('PASS phone width fits and the Machines tab reaches a machine');

  await fleetTabs.getByRole('tab', { name: /^M3 Ultra/ }).click();
  await page
    .getByRole('button', { name: 'Open chat with Fixture MLX model' })
    .click();
  await expect(page).toHaveURL(/view=chat/);
  console.log('PASS Open chat from a machine');

  // Two more Sparks that only serve models spread over all of them.
  await page.setViewportSize({ width: 1440, height: 1400 });
  const sparks = ['head', 'worker', 'spark-3', 'spark-4'];
  for (const id of sparks.slice(2)) {
    state.machines.push({
      id,
      name: `DGX Spark ${id.at(-1)}`,
      label: `Spark ${id.at(-1)}`,
      kind: 'dgx-spark',
      role: 'Worker',
      group: null,
      standalone: false,
      online: true,
      memoryTotalGiB: 121,
      memoryAvailableGiB: 9,
    });
  }
  const wideModel = {
    ...profile,
    id: 'fixture-wide',
    name: 'Fixture wide model (4x Sparks)',
    nodes: 4,
    machines: sparks,
    memoryGiB: 112,
    averagePrefillTps: 1234.5,
    averageDecodeTps: 21.5,
  };
  state.models.push(wideModel);
  state.running.push(wideModel.id);
  await page.getByRole('button', { name: 'Machines', exact: true }).click();
  await expect(fleetTabs.getByRole('tab')).toHaveCount(6);
  for (const [i, id] of sparks.entries()) {
    await fleetTabs
      .getByRole('tab', { name: new RegExp(`^Spark ${i + 1} `) })
      .click();
    const card = page.locator('#machine-' + id);
    await expect(
      card.locator('li', { hasText: 'Fixture wide model' }),
    ).toContainText('llama.cpp, 4 DGX Sparks');
    await expect(card).not.toContainText('(4x Sparks)');
    if (i > 1)
      await expect(card).toContainText(`Models that use Spark ${i + 1}`);
  }
  await expect(
    pair.locator('.machine-models', { hasText: 'Fixture wide model' }),
  ).toHaveCount(1);
  for (const n of [3, 4])
    await expect(
      sidebar
        .getByRole('button', { name: new RegExp('DGX Spark ' + n) })
        .locator('.machine-models'),
    ).toHaveText('Fixture wide model');
  await page.getByRole('button', { name: 'Library', exact: true }).click();
  await page
    .getByRole('button', { name: 'Fixture wide model', exact: true })
    .click();
  const pane = page.locator('.profile-pane-body');
  for (const row of [
    /^Machine\s*4 DGX Sparks/,
    /^Memory when loaded\s*112 GiB per machine/,
    /^Average prefill\s*1234\.5 tok\/s/,
    /^Average generation\s*21\.5 tok\/s/,
  ])
    await expect(
      pane.locator('.profile-pane-rows > *').filter({ hasText: row }),
    ).toHaveCount(1);
  assert.deepEqual(errors, []);
  console.log('PASS a four-Spark model shows on every Spark it runs on');
} finally {
  await browser.close();
}

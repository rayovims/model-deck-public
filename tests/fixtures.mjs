export function createDeckFixture() {
  const clock = () => Date.now() / 1000,
    model = 'diagnostic-model',
    repo = 'Fixture/Diagnostic-GGUF',
    id = 'a'.repeat(24);
  const flags = {
    unauthorized: false,
    offline: false,
    requestOffline: false,
    sessionStartError: false,
    detailOffline: false,
  };
  let lastSearch = '',
    sequence = 0,
    recoveryResumes = 0;
  const chats = new Map(),
    traces = [];
  const sessions = [
    {
      id: '1'.repeat(24),
      name: 'Session 1',
      startedAt: clock(),
      endedAt: null,
    },
  ];
  const profile = {
    id: model,
    name: 'Diagnostic model',
    context: 8192,
    nodes: 1,
    concurrency: 4,
    format: 'GGUF',
    ttl: 900,
    memoryGiB: 2,
    diagnostic: true,
    status: 'unloaded',
    engine: 'llama.cpp',
    managed: false,
    artifactId: null,
    defaults: { temperature: 0.7, top_p: 1, max_tokens: 2048 },
    capabilities: {
      effortLevels: ['low', 'medium', 'high'],
      thinking: true,
      tools: true,
      vision: true,
      contextEditable: true,
      contextMode: 'clone',
      contextMax: 8192,
      contextNote: 'Creates a separate personal profile.',
      parallelEditable: true,
    },
  };
  const hub = {
    id: repo,
    downloads: 24000,
    likes: 150,
    gated: false,
    private: false,
    pipeline: 'text-generation',
    formats: ['gguf'],
    license: 'apache-2.0',
  };
  const state = {
    online: true,
    serverTime: clock(),
    locked: false,
    lockReason: '',
    maintenance: true,
    machines: [
      {
        id: 'spark-1',
        name: 'DGX Spark 1',
        role: 'Head',
        online: true,
        memoryTotalGiB: 121,
        memoryAvailableGiB: 112,
        gpuUtilization: 2,
        temperature: 41,
        powerWatts: 18,
        fabricMbps: 200000,
      },
      {
        id: 'spark-2',
        name: 'DGX Spark 2',
        role: 'Worker',
        online: true,
        memoryTotalGiB: 121,
        memoryAvailableGiB: 118,
        gpuUtilization: 0,
        temperature: 38,
        powerWatts: 14,
        fabricMbps: 200000,
      },
      {
        id: 'm3-ultra',
        name: 'Mac Studio M3 Ultra',
        role: 'Standalone',
        online: true,
        memoryTotalGiB: 256,
        memoryAvailableGiB: 230,
      },
    ],
    running: [],
    loading: null,
    activeRequests: 0,
    queuedRequests: 0,
    lanes: [
      {
        id: 'head',
        machines: ['head', 'worker'],
        activeRequests: 0,
        queuedRequests: 0,
        held: false,
        operation: null,
        model: null,
      },
      {
        id: 'm3-ultra',
        machines: ['m3-ultra'],
        activeRequests: 0,
        queuedRequests: 0,
        held: false,
        operation: null,
        model: null,
      },
    ],
    runtime: [],
    models: [profile],
    disks: ['head', 'worker', 'm3-ultra'].map((id) => ({
      id,
      name:
        id === 'head'
          ? 'DGX Spark 1'
          : id === 'worker'
            ? 'DGX Spark 2'
            : 'Mac Studio M3 Ultra',
      online: true,
      total: 4e12,
      free: 160e9,
      reserved: 0,
    })),
    downloads: [],
    artifacts: [],
    operations: [],
    hasHubToken: false,
    hasBraveKey: false,
    tuneCalls: 0,
    apiBase: 'http://192.168.1.124:9292/v1',
    engines: [
      { id: 'llama.cpp', available: true, promptProgress: true },
      { id: 'vllm', available: true, promptProgress: true },
      { id: 'mlx', available: true, promptProgress: false },
    ],
  };
  const stored = [
    {
      id: 'disk-personal',
      name: 'Personal archive model',
      origin: 'existing',
      destination: 'head',
      bytes: 50e9,
      reclaimBytes: 50e9,
      profiles: [],
      protected: false,
      reason: '',
    },
    {
      id: 'disk-qualified',
      name: 'Qualified model',
      origin: 'existing',
      destination: 'head',
      bytes: 60e9,
      reclaimBytes: 60e9,
      profiles: ['qualified'],
      protected: true,
      reason: 'Used by an existing runtime profile. Its files are protected.',
    },
    {
      id: 'managed-copy-head',
      artifactId: 'storage-diagnostic',
      name: 'Diagnostic copy',
      origin: 'ownlight',
      destination: 'head',
      bytes: 24e6,
      reclaimBytes: 24e6,
      profiles: [model],
      protected: false,
      reason: '',
    },
    {
      id: 'managed-copy-worker',
      artifactId: 'storage-diagnostic',
      name: 'Diagnostic copy',
      origin: 'ownlight',
      destination: 'worker',
      bytes: 24e6,
      reclaimBytes: 24e6,
      profiles: [],
      protected: false,
      reason: '',
    },
  ];
  let preview = null;
  // Duet Studio as the bridge serves it. enableStudio() adds the PC it renders
  // on and turns the Studio surface on; the other suites leave it off.
  const studio = {
    refuseOutside: false,
    runs: [],
    stops: [],
    deepseekCalls: [],
    job: null,
    polls: 0,
    projects: [
      {
        name: 'fixture-duet',
        edited: clock() - 3600,
        seconds: 21.6,
        shots: 3,
        steps: {
          stems: true,
          split: true,
          voices: true,
          keyframes: true,
          render: false,
          upscale: false,
          assemble: false,
        },
        rendered: 1,
        upscaled: 0,
        status: 'Rendered 1 of 3 shots',
        thumb: 'studio/thumb/fixture-duet/keyframes/shot01.png?w=480',
        final: null,
      },
      {
        name: 'fixture-finished',
        edited: clock() - 86400 * 3,
        seconds: 14.4,
        shots: 2,
        steps: {
          stems: true,
          split: true,
          voices: true,
          keyframes: true,
          render: true,
          upscale: true,
          assemble: true,
        },
        rendered: 2,
        upscaled: 2,
        status: 'Final video',
        thumb: 'studio/poster/fixture-finished',
        final: 'studio/file/fixture-finished/fixture-finished_final.mp4',
      },
    ],
    rows: [
      {
        name: '5090 GPU0',
        where: 'PC, RTX 5090',
        online: true,
        load: 4,
        mem_used: 2.1,
        mem_total: 31.8,
        activity: ['ComfyUI :8188: 0 running, 0 queued'],
        problem: '',
        machine: 'dual-5090',
      },
      {
        name: '5090 GPU1',
        where: 'PC, RTX 5090',
        online: true,
        load: 2,
        mem_used: 1.4,
        mem_total: 31.8,
        activity: ['ComfyUI :8189: 0 running, 0 queued'],
        problem: '',
        machine: 'dual-5090',
      },
      {
        name: 'head Spark',
        where: 'DGX Spark, 192.0.2.10',
        online: true,
        load: 1,
        mem_used: 104.2,
        mem_total: 119.7,
        activity: ['DeepSeek running: Up 3 hours'],
        problem: '',
        machine: 'head',
      },
      {
        name: 'spark2',
        where: 'DGX Spark, 192.0.2.12, through the head',
        online: true,
        load: 0,
        mem_used: 103.8,
        mem_total: 119.7,
        activity: ['DeepSeek running: Up 3 hours'],
        problem: '',
        machine: 'worker',
      },
    ],
    deepseek: {
      state: 'running',
      can_start: false,
      can_stop: true,
      blocked: '',
      action: null,
    },
  };
  const studioDetail = {
    name: 'fixture-duet',
    project: {
      song: 'song.wav',
      characters: {
        left: {
          photo: 'chars/left.png',
          describe: 'Fixture singer with short dark hair and round glasses',
          voice: 'chars/voice_left.wav',
          semitones: -2,
        },
        right: {
          photo: 'chars/right.png',
          describe: 'Fixture singer with a grey beard and a denim jacket',
          voice: '',
          semitones: 0,
        },
      },
      shots: [
        {
          start: 0,
          end: 7.2,
          camera: 'Medium two-shot from the waist up, both facing the camera',
          action: 'Both lean toward the microphone',
        },
        {
          start: 7.2,
          end: 14.4,
          camera: 'Medium close-up from the chest up',
        },
        {
          start: 14.4,
          end: 21.6,
          camera: 'Medium-wide shot from the knees up',
          action: 'The left singer turns to the right singer',
        },
      ],
    },
    steps: studio.projects[0].steps,
    keyframes: [1, 2, 3].map((shot) => ({
      shot,
      url: `studio/file/fixture-duet/keyframes/shot0${shot}.png`,
      seed: 1000 + shot,
    })),
    shots: [1, 2, 3].map((shot) => ({
      shot,
      start: (shot - 1) * 7.2,
      end: shot * 7.2,
      preview: shot === 1 ? 'studio/file/fixture-duet/shots/shot01.mp4' : null,
      rendered: shot === 1,
      upscaled: false,
    })),
    final: null,
    final_preview: null,
    edited: clock() - 3600,
    job: null,
  };
  const studioPc = {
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
    gpuMemoryTotalGiB: 63.6,
    gpuMemoryUsedGiB: 3.5,
    gpuUtilization: 3,
  };
  function enableStudio() {
    state.machines.push(studioPc);
    state.disks.push({
      id: studioPc.id,
      name: studioPc.name,
      online: true,
      total: 2e12,
      free: 1e12,
      reserved: 0,
    });
    state.lanes.push({
      id: studioPc.id,
      machines: [studioPc.id],
      activeRequests: 0,
      queuedRequests: 0,
      held: false,
      operation: null,
      model: null,
    });
    state.studio = {
      online: true,
      problem: '',
      updated: clock(),
      machine: studioPc.id,
      jobs: [],
      deepseek: studio.deepseek,
    };
    syncStudio();
  }
  // What the server folds into the fleet state while a job runs.
  function syncStudio() {
    const job = studio.job?.state === 'running' ? studio.job : null;
    const lane = state.lanes.find((l) => l.id === studioPc.id);
    Object.assign(lane, {
      held: !!job,
      operation: job ? 'render' : null,
      model: null,
    });
    if (job) Object.assign(lane, { label: job.label, project: job.project });
    else {
      delete lane.label;
      delete lane.project;
    }
    state.studio.jobs = job
      ? [
          {
            id: job.id,
            project: job.project,
            label: job.label,
            step: job.current,
            steps: job.steps,
            groups: job.groups,
            started: job.started,
            machines: [studioPc.id],
          },
        ]
      : [];
    const gpu = (port) => `ComfyUI :${port}: ${job ? 1 : 0} running, 0 queued`;
    studio.rows[0].activity = [
      ...(job
        ? [`Duet Studio job: ${job.label} on ${job.project}, step render`]
        : []),
      gpu(8188),
    ];
    studio.rows[1].activity = [
      ...(job
        ? [`Duet Studio job: ${job.label} on ${job.project}, step render`]
        : []),
      gpu(8189),
    ];
    studioPc.activity = [
      ...(job
        ? [`Duet Studio job: ${job.label} on ${job.project}, step render`]
        : []),
      '5090 GPU0: ' + gpu(8188),
      '5090 GPU1: ' + gpu(8189),
    ];
  }
  function studioImage(label) {
    return `<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270"><rect width="480" height="270" fill="#3A3632"/><text x="24" y="246" fill="#A59E92" font-family="sans-serif" font-size="20">${label}</text></svg>`;
  }
  function artifact() {
    return {
      id,
      repo,
      revision: 'b'.repeat(40),
      name: 'diagnostic.gguf',
      format: 'gguf',
      files: [
        { name: 'diagnostic.gguf', size: 24000000, sha256: 'c'.repeat(64) },
      ],
      total: 24000000,
      destinations: ['head'],
      completedAt: clock(),
    };
  }
  function done(chat) {
    const trace = traces.find((t) => t.id === chat.activeRequest);
    if (!trace) return;
    trace.status = 'completed';
    trace.completedAt = clock();
    trace.completionTokens = 18;
    trace.ttftMs = 32;
    trace.decodeTps = 45;
    trace.finishReason = 'stop';
    trace.contextUsed = 58;
    chat.messages.at(-1).content =
      'Diagnostic complete. Your model is responding.';
    chat.messages.at(-1).status = 'completed';
    chat.activeRequest = null;
    chat.updatedAt = clock();
    state.activeRequests = 0;
    state.lanes[0].activeRequests = 0;
  }
  const usageSettings = {
    since: '2026-09-15',
    timeZone: 'America/New_York',
    electricityCentsPerKwh: null,
    cloudModels: {},
  };
  function usageFigures(scale) {
    return {
      requests: 10 * scale,
      inputTokens: 200000 * scale,
      outputTokens: 4000 * scale,
      cachedTokens: 150000 * scale,
      cacheUnknownTokens: 0,
      decodeTps: 40,
      promptTps: 900,
      cloudCost: null,
      unpricedTokens: 204000 * scale,
      energyKwh: 0.5 * scale,
      energySeconds: 3600 * scale,
      powerCost: null,
    };
  }
  function usageReport() {
    const period = (scale) => ({
      ...usageFigures(scale),
      byModel: [
        {
          model: profile.id,
          name: profile.name,
          cloudModel: usageSettings.cloudModels[profile.id] || null,
          ...usageFigures(scale),
        },
      ],
      byClient: [{ client: 'chat', ...usageFigures(scale) }],
    });
    return {
      serverTime: clock(),
      today: '2026-09-16',
      settings: usageSettings,
      prices: {},
      pricesCheckedAt: null,
      priceError: null,
      wattsNow: 100,
      periods: { today: period(1), since: period(2), all: period(2) },
      days: [
        { date: '2026-09-15', ...usageFigures(1) },
        { date: '2026-09-16', ...usageFigures(1) },
      ],
    };
  }
  async function route(route) {
    const req = route.request(),
      url = new URL(req.url()),
      path = url.pathname.replace('/api/deck/', ''),
      method = req.method(),
      body = req.postDataJSON() || {};
    const reply = (value, status = 200) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(value),
      });
    if (flags.unauthorized)
      return reply(
        {
          error: { message: 'This workspace is available only to its owner.' },
        },
        403,
      );
    if (flags.offline || (flags.requestOffline && path === 'requests'))
      return reply(
        { error: { message: 'The machine connection ended. Retry shortly.' } },
        503,
      );
    if (path === 'state') return reply({ ...state, serverTime: clock() });
    if (path === 'usage') return reply(usageReport());
    if (path === 'usage/settings' && method === 'PUT') {
      const { cloudModels = {}, ...rest } = body;
      Object.assign(usageSettings, rest);
      for (const [model, cloud] of Object.entries(cloudModels))
        if (cloud) usageSettings.cloudModels[model] = cloud;
        else delete usageSettings.cloudModels[model];
      return reply(usageReport());
    }
    // Like the server, recovery refuses while requests run and otherwise
    // clears the quarantine and the maintenance flag.
    if (path === 'recovery/resume' && method === 'POST') {
      recoveryResumes++;
      if (state.activeRequests)
        return reply(
          {
            error: {
              message:
                'Recovery waits until running requests and model operations finish.',
            },
          },
          409,
        );
      Object.assign(state, {
        locked: false,
        lockReason: '',
        maintenance: false,
      });
      return reply({ quarantined: false });
    }
    const power = /^machines\/([a-z0-9-]+)\/(wake|sleep)$/.exec(path);
    if (power && method === 'POST') {
      const machine = state.machines.find((m) => m.id === power[1]);
      if (!machine?.power)
        return reply(
          {
            error: {
              message:
                'This machine has no power control in the machine registry.',
            },
          },
          409,
        );
      if (power[2] === 'sleep' && !machine.online)
        return reply(
          {
            error: {
              message:
                machine.name + ' is not answering. It may already be asleep.',
            },
          },
          409,
        );
      const waking = power[2] === 'wake';
      machine.power = {
        control: true,
        state: waking ? 'waking' : 'sleeping',
        since: clock(),
      };
      // The guard's next probes settle the change; the fixture does so after
      // one state poll has shown the transition.
      setTimeout(() => {
        machine.online = waking;
        machine.power = {
          control: true,
          state: waking ? 'awake' : 'asleep',
          since: clock(),
        };
        const disk = state.disks.find((d) => d.id === machine.id);
        if (disk) disk.online = waking;
      }, 4000);
      return reply({ machine: machine.id, power: machine.power });
    }
    if (path === 'storage') return reply({ items: stored, disks: state.disks });
    if (path === 'storage/preview-delete') {
      const item = stored.find((item) => item.id === body.id);
      if (!item || item.protected)
        return reply({ error: { message: 'This model is protected.' } }, 409);
      preview = { ...item, token: 'preview-token', expiresAt: clock() + 300 };
      return reply(preview);
    }
    if (path === 'storage/delete') {
      if (!preview || body.token !== preview.token)
        return reply({ error: { message: 'Review deletion again.' } }, 409);
      const index = stored.findIndex((item) => item.id === preview.id);
      if (index >= 0) stored.splice(index, 1);
      state.disks.find((d) => d.id === preview.destination).free +=
        preview.reclaimBytes;
      const operation = {
        id: 'delete-' + ++sequence,
        kind: 'delete-storage',
        status: 'completed',
        startedAt: clock(),
        completedAt: clock(),
      };
      state.operations.unshift(operation);
      preview = null;
      return reply(operation);
    }
    if (path === 'settings/brave') {
      state.hasBraveKey = !!body.key;
      return reply({ hasBraveKey: state.hasBraveKey });
    }
    const currentSession = () => sessions.find((s) => s.endedAt === null);
    for (const trace of traces) trace.sessionId ||= currentSession().id;
    if (path === 'sessions') {
      if (method === 'DELETE') {
        traces.length = 0;
        sessions.length = 0;
        sessions.push({
          id: (++sequence).toString(16).padStart(24, '0'),
          name: 'Session 1',
          startedAt: clock(),
          endedAt: null,
        });
      }
      if (method === 'POST') {
        if (flags.sessionStartError)
          return reply(
            {
              error: {
                message: 'The session could not be started. Try again.',
              },
            },
            503,
          );
        currentSession().endedAt = clock();
        const session = {
          id: (++sequence).toString(16).padStart(24, '0'),
          name: 'Session ' + (sessions.length + 1),
          startedAt: clock(),
          endedAt: null,
        };
        sessions.unshift(session);
        return reply(session);
      }
      return reply({
        sessions: sessions.map((s) => {
          const rows = traces.filter((t) => t.sessionId === s.id);
          const mean = (key) => {
            const values = rows
              .map((t) => t[key])
              .filter((v) => typeof v === 'number');
            return values.length
              ? values.reduce((a, b) => a + b, 0) / values.length
              : null;
          };
          return {
            ...s,
            requestCount: rows.length,
            outputTokens: rows.reduce(
              (n, t) =>
                n + (t.totalCompletionTokens ?? t.completionTokens ?? 0),
              0,
            ),
            inputTokens: rows.reduce(
              (n, t) => n + (t.totalPromptTokens ?? t.promptTokens ?? 0),
              0,
            ),
            missingOutputCounts: rows.filter((t) => t.completionTokens == null)
              .length,
            errors: rows.filter((t) =>
              ['failed', 'rejected'].includes(t.status),
            ).length,
            activeRequests: rows.filter((t) => !t.completedAt).length,
            averageDurationMs: null,
            averageDecodeTps: mean('decodeTps'),
            averagePromptTps: mean('promptTps'),
            averageTtftMs: mean('ttftMs'),
            averageQueuedMs: mean('queuedMs'),
          };
        }),
        serverTime: clock(),
      });
    }
    if (path === 'requests') {
      if (method === 'DELETE') traces.length = 0;
      const session = url.searchParams.get('session');
      let matching = session
        ? traces.filter((t) => t.sessionId === session)
        : traces;
      matching = [...matching].sort(
        (a, b) => b.startedAt - a.startedAt || b.id.localeCompare(a.id),
      );
      const before = url.searchParams.get('before');
      if (before) {
        const [stamp, id] = before.split(':');
        matching = matching.filter(
          (t) =>
            t.startedAt < Number(stamp) ||
            (t.startedAt === Number(stamp) && t.id < id),
        );
      }
      const more = !url.searchParams.has('since') && matching.length > 500;
      if (more) matching = matching.slice(0, 500);
      const last = matching.at(-1);
      // Every row is returned on each poll; tests mutate traces in place.
      return reply({
        requests: matching,
        nextBefore: more ? `${last.startedAt}:${last.id}` : null,
        currentSessionId: currentSession().id,
        serverTime: clock(),
      });
    }
    if (path.startsWith('requests/')) {
      if (flags.detailOffline)
        return reply(
          { error: { message: 'Request details connection ended.' } },
          503,
        );
      const trace = traces.find((t) => t.id === path.split('/')[1]);
      if (!trace)
        return reply(
          { error: { message: 'Request no longer retained.' } },
          404,
        );
      const chat = chats.get(trace.chatId);
      const output =
        chat?.messages.find((m) => m.id === trace.id)?.content ||
        trace.testResponse ||
        '';
      return reply({
        ...trace,
        details:
          trace.source === 'customer'
            ? null
            : trace.testDetails || {
                previewBytes: 16384,
                rounds: [
                  {
                    number: 1,
                    method: 'POST',
                    endpoint: trace.endpoint || '/v1/chat/completions',
                    engine: trace.engine || 'llama.cpp',
                    stream: true,
                    httpStatus: 200,
                    startedAt: trace.startedAt,
                    request: {
                      model: trace.model,
                      stream: true,
                      messages: [
                        {
                          role: 'user',
                          content:
                            chat?.messages.find((m) => m.role === 'user')
                              ?.content || 'Personal API diagnostic',
                        },
                      ],
                    },
                    response: output
                      ? {
                          choices: [
                            {
                              index: 0,
                              message: { role: 'assistant', content: output },
                            },
                          ],
                        }
                      : null,
                    requestTruncated: false,
                    responseTruncated: false,
                    eventCount: output ? 2 : 0,
                    events: output
                      ? [
                          {
                            at: clock(),
                            data: { choices: [{ delta: { content: output } }] },
                          },
                        ]
                      : [],
                  },
                ],
              },
      });
    }
    if (path === 'hub/search') {
      lastSearch = url.searchParams.get('q');
      return reply({ models: lastSearch === 'no-results' ? [] : [hub] });
    }
    if (path === 'hub/repository')
      return reply({
        repo,
        revision: 'b'.repeat(40),
        summary: hub,
        files: artifact().files,
        options: [
          {
            id: 'diagnostic.gguf',
            label: 'diagnostic.gguf',
            format: 'gguf',
            size: 24000000,
            fileCount: 1,
            files: ['diagnostic.gguf'],
          },
        ],
      });
    if (path === 'downloads' && method === 'POST') {
      state.downloads = [
        {
          ...artifact(),
          option: 'diagnostic.gguf',
          status: 'downloading',
          bytes: 12000000,
          speed: 2e6,
          file: 'diagnostic.gguf',
          createdAt: clock(),
          targets: {
            head: { bytes: 12000000, status: 'downloading', total: 24000000 },
          },
        },
      ];
      return reply(state.downloads[0]);
    }
    if (path.startsWith('downloads/')) {
      const job = state.downloads[0],
        action = path.split('/').at(-1);
      job.status =
        action === 'pause'
          ? 'paused'
          : action === 'cancel'
            ? 'cancelled'
            : 'downloading';
      return reply(job);
    }
    if (path === 'settings/huggingface') {
      state.hasHubToken = !!body.token;
      return reply({ hasHubToken: state.hasHubToken });
    }
    if (path === 'models/settings') {
      state.models.find((m) => m.id === body.model).defaults = body.parameters;
      return reply({ model: body.model, parameters: body.parameters });
    }
    if (path === 'models/tune') {
      // The first call answers with the arithmetic; the review lands on the next.
      const reviewed = state.tuneCalls++ > 0;
      return reply({
        engine: 'vllm',
        machines: 1,
        facts: {
          weightsGiBPerMachine: 42.1,
          machineGiB: 121,
          runtimeGiB: 87.1,
          freeGiBNow: 110.4,
          kvBytesPerToken: 262144,
          kvCacheGiB: 32,
          contextCeiling: 262144,
          machines: 1,
          architecture: 'qwen4_exp',
          quantization: 'modelopt',
          attentionLayers: 16,
          kvHeads: 8,
          headDim: 128,
        },
        limits: {
          context: [512, 262144],
          parallel: [1, 16],
          memoryFraction: [0.1, 0.85],
          maxImages: [1, 64],
        },
        computed: {
          context: 32768,
          parallel: 4,
          memoryFraction: 0.71,
          maxImages: 8,
        },
        settings: {
          context: 32768,
          parallel: 4,
          memoryFraction: 0.71,
          maxImages: reviewed ? 16 : 64,
          loadFormat: 'runai_streamer',
        },
        reviewed,
        reviewing: !reviewed,
        note: reviewed
          ? 'Raised the image limit for a vision model that reads page scans.'
          : null,
      });
    }
    if (path === 'models/configure' && body.model) {
      const target = state.models.find((m) => m.id === body.model);
      target.context = body.context;
      if (body.parallel) target.concurrency = body.parallel;
      return reply({ status: 'running' });
    }
    if (path === 'models/configure') {
      state.models.push({
        ...profile,
        id: 'deck-' + 'd'.repeat(16),
        name: body.name,
        managed: true,
        artifactId: id,
        capabilities: { ...profile.capabilities, contextMode: 'update' },
      });
      return reply({ id: 'operation', status: 'running' });
    }
    if (path === 'models/load') {
      state.running = [body.model];
      return reply({ id: 'operation', status: 'running' });
    }
    if (path === 'models/unload') {
      state.running = [];
      return reply({ id: 'operation', status: 'running' });
    }
    if (path === 'models/remove-profile') {
      state.models = state.models.filter((m) => m.id !== body.model);
      return reply({ status: 'running' });
    }
    if (path.startsWith('artifacts/') && method === 'DELETE') {
      state.artifacts = [];
      state.downloads = [];
      return reply({ status: 'running' });
    }
    if (path === 'chats') {
      if (method === 'POST') {
        const id = (++sequence).toString(16).padStart(24, '0');
        const chat = {
          id,
          title: 'New conversation',
          model: body.model,
          createdAt: clock(),
          updatedAt: clock(),
          activeRequest: null,
          messages: [],
          parameters: {
            system: '',
            ...state.models.find((m) => m.id === body.model).defaults,
          },
        };
        chats.set(id, chat);
        return reply(chat);
      }
      return reply({ chats: [...chats.values()].reverse() });
    }
    const match = path.match(
      /^chats\/([a-f0-9]{24})(?:\/(messages|stop|settings))?$/,
    );
    if (match) {
      const chat = chats.get(match[1]);
      if (!chat)
        return reply({ error: { message: 'Conversation not found.' } }, 409);
      if (method === 'DELETE') {
        chats.delete(chat.id);
        return reply({ deleted: true });
      }
      if (match[2] === 'messages') {
        if (body.retry) chat.messages.splice(-2);
        const request = 'req-' + ++sequence,
          at = clock();
        chat.model = body.model;
        chat.title = body.content || 'Describe this image.';
        chat.parameters = {
          system: body.system,
          temperature: body.temperature,
          max_tokens: body.max_tokens,
          top_p: body.top_p,
          seed: body.seed,
          reasoning_effort: body.reasoning_effort,
          thinking: body.thinking,
          web: body.web,
        };
        chat.messages.push(
          {
            id: 'u' + sequence,
            role: 'user',
            content: body.content || 'Describe this image.',
            images: body.images,
            createdAt: at,
          },
          {
            id: request,
            role: 'assistant',
            content: '',
            status: 'running',
            requestId: request,
            model: body.model,
            createdAt: at,
          },
        );
        chat.activeRequest = request;
        chat.updatedAt = at;
        if (!state.running.length) state.running = [body.model];
        traces.unshift({
          id: request,
          model: body.model,
          source: 'ownlight',
          endpoint: '/v1/chat/completions',
          method: 'POST',
          api: 'OpenAI Chat Completions',
          engine: 'llama.cpp',
          stream: true,
          httpStatus: 200,
          detailsAvailable: true,
          chatId: chat.id,
          status: 'processing',
          startedAt: at,
          updatedAt: at,
          cold: false,
          promptTokens: 40,
          completionTokens: null,
          ttftMs: null,
          decodeTps: null,
          promptTps: 1000,
          promptProgress: { total: 40, processed: 20, cache: 0, time_ms: 20 },
          promptProgressSource: 'stream',
          finishReason: null,
          error: null,
          completedAt: null,
          admittedAt: at,
          queuedMs: null,
          contextTotal: 8192,
          contextUsed: 40,
          cacheTokens: 0,
          decodeTpsEstimated: false,
        });
        state.activeRequests = 1;
        state.lanes[0].activeRequests = 1;
        return reply(chat);
      }
      if (match[2] === 'stop') {
        const t = traces.find((t) => t.id === chat.activeRequest);
        if (t) {
          t.status = 'cancelled';
          t.completedAt = clock();
        }
        chat.messages.at(-1).status = 'cancelled';
        chat.activeRequest = null;
        chat.updatedAt = clock();
        state.activeRequests = 0;
        state.lanes[0].activeRequests = 0;
        return reply(chat);
      }
      if (match[2] === 'settings') {
        chat.parameters = Object.fromEntries(
          Object.entries(body).filter(
            ([key, value]) => key !== 'model' && value !== null,
          ),
        );
        chat.updatedAt = clock();
        return reply(chat);
      }
      return reply(chat);
    }
    if (path.startsWith('studio/'))
      return studioRoute(route, path, method, body);
    return reply({ error: { message: 'Unhandled test route: ' + path } }, 500);
  }
  function studioRoute(route, path, method, body) {
    const reply = (value, status = 200) =>
      route.fulfill({
        status,
        contentType: 'application/json',
        body: JSON.stringify(value),
      });
    const media = /^studio\/(file|thumb|poster)\/(.+)$/.exec(path);
    if (media && media[2].endsWith('.mp4'))
      return reply(
        { error: { message: 'That studio file is not there any more.' } },
        404,
      );
    if (media)
      return route.fulfill({
        status: 200,
        contentType: 'image/svg+xml',
        body: studioImage(media[2].split('?')[0].split('/').at(-1)),
      });
    if (path === 'studio/projects')
      return reply({ projects: studio.projects, job: studio.job });
    const project = /^studio\/projects\/([^/]+)(\/run)?$/.exec(path);
    if (project && !project[2]) {
      if (project[1] !== studioDetail.name)
        return reply(
          { error: { message: 'Duet Studio has nothing at that name.' } },
          404,
        );
      return reply({ ...studioDetail, job: studio.job });
    }
    if (project && method === 'POST') {
      studio.runs.push(body);
      if (
        studio.job?.state === 'running' ||
        (studio.refuseOutside && !body.force)
      )
        return reply(
          {
            error: {
              message:
                'duet.py is already running outside Duet Studio (fixture-duet render). A second job would compete for the GPUs and slow both down. Wait for it to finish, or start anyway.',
              code: 'studio_refused',
              outside: true,
            },
          },
          409,
        );
      const steps = body.steps[0] === 'remaining' ? ['render'] : body.steps;
      studio.job = {
        id: '20260923-1015' + String(studio.runs.length).padStart(2, '0'),
        project: project[1],
        label:
          steps.join(', ') +
          (body.shots?.length ? ' shots ' + body.shots.join(',') : ''),
        state: 'running',
        current: steps[0],
        started: clock(),
        ended: null,
        exit_code: null,
        note: '',
        steps,
        groups: ['5090s'],
      };
      studio.polls = 0;
      syncStudio();
      return reply({ ok: true, job: studio.job });
    }
    if (path === 'studio/job') {
      const job = studio.job;
      studio.polls += 1;
      return reply({
        job,
        running: job?.state === 'running' ? [job] : [],
        log: job
          ? `shot ${studio.polls}: sampling step ${studio.polls}/8\n`
          : '',
        offset: studio.polls * 40,
        upscale: [],
        now: clock(),
      });
    }
    if (path === 'studio/job/stop') {
      studio.stops.push(body);
      if (
        !studio.job ||
        studio.job.id !== body.job ||
        studio.job.state !== 'running'
      )
        return reply(
          {
            error: {
              message:
                'That job is not running any more. Reload the page to see the current jobs.',
            },
          },
          400,
        );
      studio.job = {
        ...studio.job,
        state: 'stopped',
        ended: clock(),
        note: 'Stopped from Duet Studio.',
      };
      syncStudio();
      return reply({ ok: true });
    }
    if (path === 'studio/machines')
      return reply({
        rows: studio.rows,
        deepseek: studio.deepseek,
        updated: clock(),
        now: clock(),
      });
    const deepseek = /^studio\/deepseek\/(start|stop)$/.exec(path);
    if (deepseek) {
      studio.deepseekCalls.push(deepseek[1]);
      Object.assign(
        studio.deepseek,
        deepseek[1] === 'stop'
          ? {
              state: 'stopped',
              can_start: true,
              can_stop: false,
              action: {
                what: 'stop',
                ok: true,
                message: 'DeepSeek stopped on both Sparks at 10:02.',
                at: clock(),
              },
            }
          : { state: 'running', can_start: false, can_stop: true },
      );
      return reply({ ok: true, message: 'Done.' });
    }
    return reply({ error: { message: 'Studio operation not found.' } }, 404);
  }
  return {
    flags,
    state,
    profile,
    artifact,
    chats,
    traces,
    hub,
    model,
    repo,
    done,
    clock,
    route,
    studio,
    enableStudio,
    get lastSearch() {
      return lastSearch;
    },
    get recoveryResumes() {
      return recoveryResumes;
    },
  };
}

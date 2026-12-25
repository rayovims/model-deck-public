import type { StudioState } from './studio';
export type View =
  | 'discover'
  | 'library'
  | 'machines'
  | 'developer'
  | 'chat'
  | 'tasks'
  | 'studio'
  | 'images'
  | 'voice'
  | 'usage';
export type Engine =
  | 'llama.cpp'
  | 'vllm'
  | 'mlx'
  | 'sglang'
  | 'sglang-omni'
  | 'ds4'
  | 'ninfer';
export type NInferSettings = {
  device: number;
  speculation: 'none' | 'mtp' | 'dflash' | 'dflash2';
  draftTokens: number;
  kvDtype: 'bf16' | 'int8' | 'fp8' | 'nvfp4' | 'k8v4';
  kvCapacity: number | 'auto';
  prefillChunk: number;
  hostKvMiB: number;
  deviceStateSlots: number;
  hostStateSlots: number;
  vision: boolean;
  preserveThinking: boolean;
  cudaGraphs: boolean;
  prefixReuse: boolean;
  draftHead: boolean;
};
export type MachineId = string;
export type GenerationSettings = {
  temperature?: number;
  max_tokens?: number;
  top_p?: number;
  seed?: number;
  reasoning_effort?: string;
  thinking?: boolean;
};
export type Model = {
  id: string;
  name: string;
  context: number;
  nodes: number;
  machine?: MachineId;
  /** Every machine it runs on, its own first. */
  machines?: MachineId[];
  /** Tokens over time in the whole usage ledger, absent until measured. */
  averagePrefillTps?: number;
  averageDecodeTps?: number;
  typicalLoadSeconds?: number | null;
  concurrency: number;
  format: string;
  ttl: number;
  memoryGiB: number;
  diagnostic?: boolean;
  status: string;
  engine: Engine;
  managed: boolean;
  artifactId: string | null;
  defaults?: GenerationSettings;
  capabilities?: {
    effortLevels: string[];
    thinking: boolean;
    contextEditable: boolean;
    contextMax: number;
    contextNote: string;
    contextMode?: 'update' | 'clone';
    reasoningFormat?: 'template' | 'top-level';
    thinkingKey?: 'thinking' | 'enable_thinking';
    tools?: boolean;
    vision?: boolean;
    speech?: boolean;
    parallelEditable?: boolean;
    parallelMax?: number;
    speculationModes?: string[];
    imagesEditable?: boolean;
    maxImages?: number | null;
  };
  runtimeSettings?: {
    cpu: boolean;
    memoryFraction: number;
    eager: boolean;
    maxImages?: number;
    loadFormat?: 'auto' | 'runai_streamer';
    ninfer?: NInferSettings;
  };
};
export type TunedSettings = {
  context: number;
  parallel: number;
  memoryFraction?: number;
  maxImages?: number;
  loadFormat?: 'auto' | 'runai_streamer';
};
export type Tuning = {
  engine: Engine;
  machines: number;
  facts: {
    weightsGiBPerMachine: number;
    machineGiB: number;
    runtimeGiB: number;
    freeGiBNow: number | null;
    kvBytesPerToken: number;
    kvCacheGiB: number;
    contextCeiling: number;
    machines: number;
    architecture: string;
    quantization: string | null;
    attentionLayers: number;
    kvHeads: number;
    headDim: number;
  };
  limits: Record<string, [number, number]>;
  computed: TunedSettings;
  settings: TunedSettings;
  reviewed: boolean;
  reviewing: boolean;
  note: string | null;
};
export type RuntimeCounters = {
  model: string;
  engine: string;
  at: number;
  slotsTotal: number | null;
  requestsProcessing: number;
  requestsDeferred: number;
  busySlots?: number | null;
  kvCacheUsage: number | null;
  kvCacheTokens: number | null;
  promptTps: number | null;
  decodeTps: number | null;
};
export type Disk = {
  id: MachineId;
  name: string;
  online: boolean;
  total: number;
  free: number;
  reserved: number;
};
export type MachinePower = {
  control: boolean;
  state: 'awake' | 'asleep' | 'waking' | 'sleeping';
  since: number;
  note?: string;
};
export type Machine = {
  id: string;
  name: string;
  role: string;
  online: boolean;
  label?: string;
  kind?: 'dgx-spark' | 'mac-studio' | 'windows-pc' | 'linux-pc' | 'machine';
  group?: string | null;
  standalone?: boolean;
  engines?: string[];
  power?: MachinePower;
  memoryTotalGiB?: number;
  memoryUsedGiB?: number;
  memoryAvailableGiB?: number;
  systemMemoryTotalGiB?: number;
  systemMemoryAvailableGiB?: number;
  gpuMemoryTotalGiB?: number;
  gpuMemoryUsedGiB?: number;
  gpus?: {
    index: number;
    name: string;
    memoryTotalGiB: number;
    memoryUsedGiB: number;
  }[];
  gpuUtilization?: number;
  temperature?: number;
  powerWatts?: number;
  fabricMbps?: number;
  /** What Duet Studio reports this machine doing, one sentence a line. */
  activity?: string[];
  [key: string]: unknown;
};
export type MachineGroup = {
  id: string;
  name: string;
  label: string;
  members: string[];
};
export type ModelFile = {
  name: string;
  size: number;
  sha256?: string;
  oid?: string;
};
export type Artifact = {
  id: string;
  repo: string;
  revision: string;
  name: string;
  format: 'gguf' | 'safetensors' | 'mlx' | 'ninfer';
  files: ModelFile[];
  total: number;
  destinations: string[];
  completedAt: number;
};
export type Download = Artifact & {
  option: string;
  bytes: number;
  speed: number;
  file: string;
  status: string;
  intent?: string;
  error?: string;
  currentTarget?: string;
  createdAt: number;
  targets: Record<string, { bytes: number; status: string; total: number }>;
};
export type Operation = {
  id: string;
  kind: string;
  model: string;
  status: string;
  startedAt: number;
  completedAt?: number;
  error?: string;
};
export type LoadProgress = {
  model: string;
  fraction: number;
  elapsedSeconds: number;
  /** 0 for a model nobody has timed. */
  typicalSeconds: number;
  source: string;
};
/** One admission lane: the Spark pair shares one, each standalone machine has its own. */
export type Lane = {
  id: string;
  machines: string[];
  activeRequests: number;
  queuedRequests: number;
  held: boolean;
  operation: string | null;
  model: string | null;
  /** The Duet Studio job holding the lane, while one does. */
  label?: string;
  project?: string;
};
export type DeckState = {
  online: boolean;
  residentModels?: boolean;
  serverTime: number;
  locked: boolean;
  lockReason: string;
  maintenance: boolean;
  machines: Machine[];
  groups?: MachineGroup[];
  machineRegistry?: 'file' | 'environment';
  running: string[];
  runningModels?: { model: string; machine: string; state?: string | null }[];
  loading: LoadProgress | null;
  activeRequests: number;
  queuedRequests?: number;
  lanes?: Lane[];
  runtime?: RuntimeCounters[];
  models: Model[];
  disks: Disk[];
  downloads: Download[];
  artifacts: Artifact[];
  operations: Operation[];
  hasHubToken: boolean;
  hasBraveKey?: boolean;
  apiBase: string;
  engines: { id: string; available: boolean; promptProgress: boolean }[];
  studio?: StudioState | null;
};
export type HubModel = {
  id: string;
  downloads: number;
  likes: number;
  gated: boolean;
  private: boolean;
  pipeline: string;
  formats: string[];
  license: string | null;
};
export type DownloadOption = {
  id: string;
  label: string;
  format: 'gguf' | 'safetensors' | 'mlx' | 'ninfer';
  size: number;
  fileCount: number;
  files: string[];
};
export type Repository = {
  repo: string;
  revision: string;
  summary: HubModel;
  options: DownloadOption[];
  files: ModelFile[];
};
export type RequestSession = {
  id: string;
  name: string;
  startedAt: number;
  endedAt: number | null;
  requestCount: number;
  outputTokens: number;
  inputTokens: number;
  missingOutputCounts: number;
  errors: number;
  activeRequests: number;
  averageDurationMs: number | null;
  averageTtftMs: number | null;
  averageQueuedMs: number | null;
  averageDecodeTps: number | null;
  averagePromptTps: number | null;
};
export type RequestTrace = {
  sessionId?: string;
  totalCompletionTokens?: number;
  totalPromptTokens?: number;
  id: string;
  model: string;
  source: string;
  status: string;
  startedAt: number;
  updatedAt: number;
  completedAt: number | null;
  cold: boolean;
  promptTokens: number | null;
  completionTokens: number | null;
  ttftMs: number | null;
  decodeTps: number | null;
  promptTps: number | null;
  /** A lower bound, for a prompt with too few new tokens to give a speed. */
  promptTpsAtLeast?: number | null;
  decodeTokenSum?: number;
  decodeMsSum?: number;
  prefillTokenSum?: number;
  prefillMsSum?: number;
  promptProgress: {
    total: number;
    processed: number;
    cache: number;
    time_ms: number;
  } | null;
  promptProgressSource?:
    | 'stream'
    | 'runtime'
    | 'counters'
    | 'calibrating'
    | 'shared'
    | 'unmeasured'
    | null;
  finishReason: string | null;
  error: string | null;
  chatId?: string;
  endpoint?: string;
  method?: string;
  api?: string;
  engine?: string;
  stream?: boolean;
  httpStatus?: number | null;
  round?: number;
  phaseStartedAt?: number;
  processingStartedAt?: number | null;
  generatedChunks?: number;
  responseBytes?: number;
  detailsAvailable?: boolean;
  queuedAt?: number | null;
  admittedAt?: number | null;
  queuedMs?: number | null;
  contextTotal?: number | null;
  contextUsed?: number | null;
  cacheTokens?: number | null;
  decodeTpsEstimated?: boolean;
};
export type RequestDetail = RequestTrace & {
  details: {
    previewBytes: number;
    rounds: {
      number: number;
      endpoint: string;
      method: string;
      engine: string;
      stream: boolean;
      httpStatus?: number;
      startedAt: number;
      completedAt?: number;
      request: unknown;
      response: unknown;
      requestTruncated: boolean;
      responseTruncated: boolean;
      eventCount: number;
      events: { at: number; data: unknown }[];
    }[];
  } | null;
};
export type ChatSummary = {
  id: string;
  title: string;
  model: string;
  createdAt: number;
  updatedAt: number;
  activeRequest: string | null;
};
export type ChatMessage = {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  reasoning?: string;
  status?: string;
  error?: string;
  createdAt: number;
  requestId?: string;
  model?: string;
  images?: ChatImage[];
  toolEvents?: ToolEvent[];
};
export type ChatImage = { name: string; dataUrl: string };
export type ToolEvent = {
  id: string;
  name: string;
  status: string;
  arguments?: { query?: string; url?: string };
  result?: {
    error?: string;
    url?: string;
    title?: string;
    text?: string;
    results?: { title: string; url: string; description: string }[];
  };
};
export type Chat = ChatSummary & {
  messages: ChatMessage[];
  parameters: GenerationSettings & { system: string; web?: boolean };
};
export type StorageItem = {
  id: string;
  artifactId?: string;
  name: string;
  origin: 'existing' | 'ownlight';
  destination: MachineId;
  bytes: number;
  reclaimBytes: number;
  profiles: string[];
  protected: boolean;
  reason: string;
};
export type StoragePreview = StorageItem & { token: string; expiresAt: number };

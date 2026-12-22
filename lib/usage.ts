export type UsageFigures = {
  requests: number;
  inputTokens: number;
  outputTokens: number;
  cachedTokens: number;
  cacheUnknownTokens: number;
  decodeTps: number | null;
  promptTps: number | null;
  cloudCost: { low: number; high: number } | null;
  unpricedTokens: number;
  energyKwh: number;
  energySeconds: number;
  powerCost: number | null;
};
export type UsagePeriod = UsageFigures & {
  byModel: (UsageFigures & {
    model: string;
    name: string;
    cloudModel: string | null;
  })[];
  byClient: (UsageFigures & { client: string })[];
};
export type CloudPrice = {
  name: string;
  input: number;
  output: number;
  cached: number;
  provider: string | null;
  basis: 'maker' | 'common';
};
export type UsageSettings = {
  since: string | null;
  timeZone: string;
  electricityCentsPerKwh: number | null;
  cloudModels: Record<string, string>;
};
/** What a settings save sends: a null cloud model removes that model's price. */
export type UsageChanges = Partial<Omit<UsageSettings, 'cloudModels'>> & {
  cloudModels?: Record<string, string | null>;
};
export type UsageReport = {
  serverTime: number;
  today: string;
  settings: UsageSettings;
  prices: Record<string, CloudPrice>;
  pricesCheckedAt: number | null;
  priceError: string | null;
  wattsNow: number | null;
  periods: {
    today: UsagePeriod;
    since: UsagePeriod | null;
    all: UsagePeriod;
  };
  days: (UsageFigures & { date: string })[];
};

const CLIENTS: Record<string, string> = {
  chat: 'Model Deck chat',
  codex: 'Codex',
  'claude-code': 'Claude Code',
  api: 'Other apps',
  earlier: 'Apps, before per-app counts',
};

export function clientLabel(client: string) {
  return CLIENTS[client] ?? client;
}

export function totalTokens(figures: UsageFigures) {
  return figures.inputTokens + figures.outputTokens;
}

export function count(value: number) {
  return value.toLocaleString('en-US');
}

export function dollars(value: number | null) {
  if (value == null || !Number.isFinite(value)) return '—';
  if (value > 0 && value < 0.01) return 'under 1¢';
  return new Intl.NumberFormat('en-US', {
    style: 'currency',
    currency: 'USD',
  }).format(value);
}

/** A cloud price is a range while some input has no cache count: the low end prices it as cached. */
export function cost(value: { low: number; high: number } | null) {
  if (!value) return '—';
  const low = dollars(value.low);
  const high = dollars(value.high);
  return low === high ? low : `${low} to ${high}`;
}

export function kilowattHours(value: number, seconds: number) {
  if (!seconds) return '—';
  return (value < 10 ? value.toFixed(2) : value.toFixed(1)) + ' kWh';
}

/** Dates arrive as the owner's calendar days, so they are formatted without a time zone shift. */
export function dayLabel(date: string, weekday = true) {
  return new Intl.DateTimeFormat('en-US', {
    weekday: weekday ? 'short' : undefined,
    month: 'short',
    day: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(date + 'T00:00:00Z'));
}

export function seriesDay(since: string, today: string) {
  return (
    Math.round(
      (Date.parse(today + 'T00:00:00Z') - Date.parse(since + 'T00:00:00Z')) /
        86_400_000,
    ) + 1
  );
}

export function priceBasis(price: CloudPrice) {
  return price.basis === 'maker' && price.provider
    ? `${price.provider}’s price`
    : 'the price most providers charge';
}

export function perMillion(price: CloudPrice) {
  return `$${price.input} in, $${price.output} out, $${price.cached} cached per million tokens`;
}

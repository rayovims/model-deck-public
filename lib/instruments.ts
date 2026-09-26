export type ScaleMode = 'live' | 'rest' | 'off';
export type ScaleSize = 'panel' | 'hero';
export type RateFigureSize = 'hero' | 'panel' | 'row';
export type StateForm = 'live' | 'changing' | 'idle' | 'unavailable';
export type ModelStage =
  | 'onDisk'
  | { loading: number | null }
  | 'ready'
  | 'answering';
export type TrackMark = 'solid' | 'dashed' | 'signal';
export type ScaleTick = { fraction: number; major: boolean };

const steps = [25, 50, 100, 150, 200, 300, 400, 600, 800];

export function finiteReading(value: number | null | undefined) {
  return value != null && Number.isFinite(value) ? value : null;
}

function sample(reading: number | null | undefined) {
  const finite = finiteReading(reading);
  return finite == null ? null : Math.max(0, finite);
}

function nice(minimum: number) {
  return (
    steps.find((step) => step >= minimum) ?? Math.ceil(minimum / 200) * 200
  );
}

function fit(reading?: number | null) {
  return nice((sample(reading) ?? 0) * 1.2);
}

function majorStep(ceiling: number) {
  if (ceiling <= 25) return 5;
  if (ceiling <= 50) return 10;
  if (ceiling <= 100) return 25;
  if (ceiling <= 200) return 50;
  if (ceiling <= 400) return 100;
  return ceiling / 4;
}

function minorStep(ceiling: number) {
  const major = majorStep(ceiling);
  return major <= 10 ? major / 2 : major / 5;
}

function hold(ceiling: number, reading: number | null | undefined) {
  const value = sample(reading);
  if (value == null) return ceiling;
  if (value * 1.2 > ceiling) return nice(value * 1.2);
  const lower = nice(value * 2);
  return lower < ceiling ? lower : ceiling;
}

/**
 * The full-scale reading of a rate dial: the smallest nice step at least 1.2
 * times the reading. `hold` rises as soon as a reading needs more room and
 * falls only when a reading would fill at most half of a lower dial, so the
 * scale does not rescale on every sample. A missing or non-finite reading
 * keeps the current ceiling.
 */
export const ScaleCeiling = {
  steps,
  nice,
  fit,
  majorStep,
  minorStep,
  hold,
} as const;

export function scaleTicks(ceiling: number): ScaleTick[] {
  const minor = minorStep(ceiling);
  const perMajor = Math.round(majorStep(ceiling) / minor);
  const intervals = Math.floor(ceiling / minor + 0.001);
  const ticks = Array.from({ length: intervals + 1 }, (_, index) => ({
    fraction: (index * minor) / ceiling,
    major: index % perMajor === 0,
  }));
  if (intervals * minor < ceiling - minor / 2)
    ticks.push({ fraction: 1, major: true });
  return ticks;
}

export function scaleNumerals(ceiling: number) {
  const major = majorStep(ceiling);
  const count = Math.floor(ceiling / major + 0.001);
  return Array.from({ length: count + 1 }, (_, index) => index * major);
}

export function needleFraction(reading: number, ceiling: number) {
  return Math.min(1, Math.max(0, reading / ceiling));
}

export function rateFigure(value: number | null | undefined) {
  return finiteReading(value)?.toFixed(1) ?? null;
}

export function scaleLabel(mode: ScaleMode, value: number | null | undefined) {
  const figure = rateFigure(value);
  if (figure == null || mode === 'off') return 'Generation rate, No reading';
  const reading = `${figure} tokens per second`;
  return mode === 'rest'
    ? `Generation rate, Last reply, ${reading}`
    : `Generation rate, ${reading}`;
}

export const trackStops = ['On disk', 'Loading', 'Ready', 'Answering'];

export function trackStopIndex(stage: ModelStage) {
  if (stage === 'onDisk') return 0;
  if (stage === 'ready') return 2;
  if (stage === 'answering') return 3;
  return 1;
}

export function loadedShare(stage: ModelStage) {
  if (typeof stage === 'string') return null;
  const fraction = finiteReading(stage.loading);
  return fraction == null ? null : Math.min(1, Math.max(0, fraction));
}

export function trackPosition(stage: ModelStage) {
  if (typeof stage === 'string') return trackStopIndex(stage) / 3;
  return (loadedShare(stage) ?? 1) / 3;
}

export function trackMark(stage: ModelStage): TrackMark {
  if (stage === 'answering') return 'signal';
  return typeof stage === 'string' ? 'solid' : 'dashed';
}

export function trackLabel(stage: ModelStage) {
  const share = loadedShare(stage);
  return share == null
    ? `Model stage, ${trackStops[trackStopIndex(stage)]}`
    : `Model stage, Loading, about ${Math.round(share * 100)}%`;
}

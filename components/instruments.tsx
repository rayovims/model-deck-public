'use client';
/* oxlint-disable jsx-a11y/prefer-tag-over-role -- Each instrument is one image built from positioned marks and legends, which an img element cannot contain. */
import { useState, type ComponentProps, type ReactNode } from 'react';
import {
  finiteReading,
  loadedShare,
  needleFraction,
  rateFigure,
  ScaleCeiling,
  scaleLabel,
  scaleNumerals,
  scaleTicks,
  trackLabel,
  trackMark,
  trackPosition,
  trackStopIndex,
  trackStops,
  type ModelStage,
  type RateFigureSize,
  type ScaleMode,
  type ScaleSize,
  type StateForm,
} from '@/lib/instruments';
import { cn } from '@/lib/utils';

export type {
  ModelStage,
  RateFigureSize,
  ScaleMode,
  ScaleSize,
  StateForm,
} from '@/lib/instruments';

const dials: Record<
  ScaleSize,
  { majorTop: number; minorTop: number; baseline: number }
> = {
  panel: { majorTop: 11, minorTop: 19, baseline: 35 },
  hero: { majorTop: 11, minorTop: 24, baseline: 45 },
};

function percentOf(fraction: number) {
  return `${Number((fraction * 100).toFixed(3))}%`;
}

export type TuningScaleProps = {
  value: number | null | undefined;
  max?: number;
  mode: ScaleMode;
  size: ScaleSize;
  className?: string;
};

export function TuningScale({
  value,
  max,
  mode,
  size,
  className,
}: TuningScaleProps) {
  const [ceiling, setCeiling] = useState(() => ScaleCeiling.fit(value));
  const held = ScaleCeiling.hold(ceiling, value);
  if (held !== ceiling) setCeiling(held);
  const top = max == null ? held : ScaleCeiling.nice(max);
  const reading = finiteReading(value);
  const dial = dials[size];
  const ticks = scaleTicks(top);
  const numerals = scaleNumerals(top);
  return (
    <div
      className={cn('tuning-scale', className)}
      data-size={size}
      data-mode={mode}
      data-intervals={ticks.length - 1}
      role="img"
      aria-label={scaleLabel(mode, value)}
    >
      <div className="tuning-scale-dial">
        <svg
          className="tuning-scale-ticks"
          aria-hidden="true"
          focusable="false"
        >
          <g className="tuning-scale-minor">
            <line
              x1="0"
              x2="100%"
              y1={dial.baseline + 0.5}
              y2={dial.baseline + 0.5}
              strokeLinecap="square"
            />
            {ticks
              .filter((tick) => !tick.major)
              .map((tick) => (
                <line
                  key={tick.fraction}
                  x1={percentOf(tick.fraction)}
                  x2={percentOf(tick.fraction)}
                  y1={dial.minorTop}
                  y2={dial.baseline}
                />
              ))}
          </g>
          <g className="tuning-scale-major">
            {ticks
              .filter((tick) => tick.major)
              .map((tick) => (
                <line
                  key={tick.fraction}
                  x1={percentOf(tick.fraction)}
                  x2={percentOf(tick.fraction)}
                  y1={dial.majorTop}
                  y2={dial.baseline}
                />
              ))}
          </g>
        </svg>
        {mode !== 'off' && reading != null && (
          <div className="tuning-scale-sweep">
            <div
              className="tuning-scale-needle"
              style={{
                transform: `translateX(calc(${needleFraction(reading, top)} * (100% - 13px)))`,
              }}
            />
          </div>
        )}
      </div>
      <div
        className="tuning-scale-numerals"
        data-long={top >= 1000 || undefined}
        aria-hidden="true"
      >
        {numerals.map((numeral, index) => (
          <span
            key={numeral}
            data-edge={
              index === 0
                ? 'start'
                : index === numerals.length - 1
                  ? 'end'
                  : undefined
            }
            data-half={numeral * 2 === top || undefined}
            style={
              index === 0 || index === numerals.length - 1
                ? undefined
                : { left: `calc(${numeral / top} * (100% - 1px) + 0.5px)` }
            }
          >
            {numeral.toLocaleString('en-US')}
          </span>
        ))}
      </div>
    </div>
  );
}

export type RateFigureProps = {
  value: number | null | undefined;
  estimated?: boolean;
  atLeast?: boolean;
  unit?: string;
  size: RateFigureSize;
  className?: string;
};

export function RateFigure({
  value,
  estimated = false,
  atLeast = false,
  unit,
  size,
  className,
}: RateFigureProps) {
  const figure = rateFigure(value);
  return (
    <span className={cn('rate-figure', className)} data-size={size}>
      {figure == null ? (
        <span
          className="rate-figure-dash"
          role="img"
          aria-label="No rate reading"
        >
          —
        </span>
      ) : (
        <span className="rate-figure-value">
          {atLeast && '≥ '}
          {figure}
        </span>
      )}
      {unit && <span className="rate-figure-unit"> {unit}</span>}
      {estimated && figure != null && (
        <span className="rate-figure-estimated"> estimated</span>
      )}
    </span>
  );
}

export type StateMarkProps = {
  form: StateForm;
  label?: string;
  className?: string;
};

export function StateMark({ form, label, className }: StateMarkProps) {
  return (
    <svg
      className={cn('state-mark', className)}
      data-form={form}
      viewBox="0 0 8 8"
      focusable="false"
      role={label ? 'img' : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    >
      <circle cx="4" cy="4" r={form === 'live' ? 4 : 3.25} />
      {form === 'unavailable' && (
        <line x1="0.75" y1="7.25" x2="7.25" y2="0.75" />
      )}
    </svg>
  );
}

export type InstrumentRowProps = {
  title: ReactNode;
  value: ReactNode;
  className?: string;
};

export function InstrumentRow({ title, value, className }: InstrumentRowProps) {
  return (
    <dl className={cn('instrument-row', className)}>
      <dt className="instrument-row-title">{title}</dt>
      <dd className="instrument-row-value">{value}</dd>
    </dl>
  );
}

export type ModelTrackProps = {
  stage: ModelStage;
  labels: 'all' | 'current';
  className?: string;
};

export function ModelTrack({ stage, labels, className }: ModelTrackProps) {
  const current = trackStopIndex(stage);
  const share = loadedShare(stage);
  const shown =
    labels === 'all' ? trackStops.map((_, index) => index) : [current];
  return (
    <div
      className={cn('model-track', className)}
      data-labels={labels}
      data-mark={trackMark(stage)}
      role="img"
      aria-label={trackLabel(stage)}
    >
      <div className="model-track-line">
        <svg className="model-track-stops" aria-hidden="true" focusable="false">
          <line x1="0" x2="100%" y1="8" y2="8" />
          {trackStops.map((stop, index) => (
            <line
              key={stop}
              x1={percentOf(index / 3)}
              x2={percentOf(index / 3)}
              y1="4"
              y2="12"
            />
          ))}
        </svg>
        {share != null && (
          <div
            className="model-track-fill"
            style={{ transform: `scaleX(${share / 3})` }}
          />
        )}
        <div className="model-track-sweep">
          <div
            className="model-track-mark"
            style={{
              transform: `translateX(calc(${trackPosition(stage)} * (100% - 2.5px)))`,
            }}
          >
            <svg viewBox="0 0 2.5 16" aria-hidden="true" focusable="false">
              {trackMark(stage) === 'dashed' ? (
                <line x1="1.25" x2="1.25" y1="0" y2="16" />
              ) : (
                <rect width="2.5" height="16" />
              )}
            </svg>
          </div>
        </div>
      </div>
      <div className="model-track-labels" aria-hidden="true">
        {shown.map((index) => (
          <span
            key={trackStops[index]}
            data-stop={index}
            data-current={index === current || undefined}
          >
            {trackStops[index]}
          </span>
        ))}
      </div>
    </div>
  );
}

export function InstrumentPanel({
  className,
  ...props
}: ComponentProps<'section'>) {
  return <section className={cn('instrument-panel', className)} {...props} />;
}

export function InstrumentRule({ className }: { className?: string }) {
  return (
    <div className={cn('instrument-rule', className)} aria-hidden="true" />
  );
}

export { BrandMark } from './brand-mark';

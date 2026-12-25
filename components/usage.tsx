'use client';
import { useState } from 'react';
import { Receipt } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Busy, EmptyView, ErrorBox, useRemote } from './deck-controls';
import { InstrumentPanel, InstrumentRow, InstrumentRule } from './instruments';
import { deckApi, DeckError, rate, tokens } from '@/lib/deck-api';
import {
  clientLabel,
  cost,
  count,
  dayLabel,
  dollars,
  kilowattHours,
  perMillion,
  priceBasis,
  seriesDay,
  totalTokens,
  type UsageFigures,
  type UsagePeriod,
  type UsageChanges,
  type UsageReport,
  type UsageSettings,
} from '@/lib/usage';

type PricedModel = UsagePeriod['byModel'][number];

export function Usage() {
  const usage = useRemote<UsageReport>('usage', 5000);
  const [editing, setEditing] = useState(false);
  const [pricing, setPricing] = useState<PricedModel | null>(null);
  const report = usage.data;

  async function save(changes: UsageChanges) {
    const updated = await deckApi<UsageReport>(
      'usage/settings',
      'PUT',
      changes,
    );
    usage.setData(updated);
  }

  if (!report)
    return (
      <div className="page-body usage-page">
        <div className="page-heading">
          <h1>Usage</h1>
        </div>
        {usage.error ? (
          <ErrorBox message={usage.error.message} retry={usage.refresh} />
        ) : (
          <Busy label="Reading usage" />
        )}
      </div>
    );

  const { since, all } = report.periods;
  const series = since ?? all;
  const settings = report.settings;
  return (
    <div className="page-body usage-page">
      <div className="page-heading">
        <h1>Usage</h1>
        <Button variant="outline" onClick={() => setEditing(true)}>
          Edit counting
        </Button>
      </div>
      {usage.error && (
        <ErrorBox message={usage.error.message} retry={usage.refresh} />
      )}
      {all.requests === 0 ? (
        <EmptyView
          icon={<Receipt />}
          title="Nothing counted yet"
          description="Every finished request through Model Deck’s chat and LAN gateway adds its tokens here, by day, model and app."
        />
      ) : (
        <>
          <div className="usage-top">
            <TodayPanel report={report} />
            <CostPanel report={report} onPricePower={() => setEditing(true)} />
          </div>
          <div className="usage-ledger">
            <InstrumentPanel aria-labelledby="usage-series">
              <h2 id="usage-series" className="usage-heading">
                {settings.since
                  ? `Since ${dayLabel(settings.since, false)}, day ${seriesDay(settings.since, report.today)}`
                  : 'Everything counted'}
              </h2>
              <Totals figures={series} />
            </InstrumentPanel>
            <section className="usage-days" aria-labelledby="usage-days">
              <h2 id="usage-days" className="usage-heading">
                Each day
              </h2>
              <DayTable report={report} />
            </section>
          </div>
          <div className="usage-breakdown">
            <section aria-labelledby="usage-models">
              <h2 id="usage-models" className="usage-heading">
                Models
              </h2>
              <ModelTable
                report={report}
                period={series}
                onPrice={(model) => setPricing(model)}
              />
            </section>
            <InstrumentPanel aria-labelledby="usage-apps">
              <h2 id="usage-apps" className="usage-heading">
                Apps
              </h2>
              {series.byClient.map((c) => (
                <InstrumentRow
                  key={c.client}
                  title={clientLabel(c.client)}
                  value={`${tokens(totalTokens(c))} tokens`}
                />
              ))}
            </InstrumentPanel>
          </div>
          <p className="usage-footnote">
            {report.priceError
              ? null
              : report.pricesCheckedAt
                ? `OpenRouter prices read ${new Date(report.pricesCheckedAt * 1000).toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'short' })}. Days end at midnight, ${settings.timeZone}.`
                : `Days end at midnight, ${settings.timeZone}.`}
          </p>
          {report.priceError && <ErrorBox message={report.priceError} />}
        </>
      )}
      <CountingDialog
        open={editing}
        settings={settings}
        onClose={() => setEditing(false)}
        save={save}
      />
      <PriceDialog
        model={pricing}
        onClose={() => setPricing(null)}
        save={save}
      />
    </div>
  );
}

function TodayPanel({ report }: { report: UsageReport }) {
  const today = report.periods.today;
  return (
    <InstrumentPanel className="usage-today" aria-labelledby="usage-today">
      <div>
        <p className="usage-figure" aria-describedby="usage-today">
          {count(totalTokens(today))}
        </p>
        <p id="usage-today" className="usage-caption">
          Tokens today, {dayLabel(report.today)}
        </p>
      </div>
      <InstrumentRule />
      <Totals figures={today} brief />
    </InstrumentPanel>
  );
}

function CostPanel({
  report,
  onPricePower,
}: {
  report: UsageReport;
  onPricePower: () => void;
}) {
  const today = report.periods.today;
  const priced = today.byModel.filter(
    (m) => m.cloudModel && report.prices[m.cloudModel],
  );
  const single =
    priced.length === 1 && priced[0].cloudModel
      ? report.prices[priced[0].cloudModel]
      : null;
  return (
    <InstrumentPanel className="usage-cost" aria-labelledby="usage-cloud">
      <h2 id="usage-cloud" className="usage-heading">
        The same tokens on OpenRouter
      </h2>
      <p className="usage-panel-figure">{cost(today.cloudCost)}</p>
      <p className="usage-note">
        {single
          ? `${priced[0].name} at ${priceBasis(single)}: ${perMillion(single)}.`
          : priced.length
            ? 'Each model at its own OpenRouter price, listed under Models.'
            : 'No model used today has a cloud price yet. Set one under Models.'}
        {today.cacheUnknownTokens > 0 &&
          ` ${tokens(today.cacheUnknownTokens)} read tokens have no cache count, so the price is a range.`}
        {today.unpricedTokens > 0 &&
          ` ${tokens(today.unpricedTokens)} tokens from models without a cloud price are left out.`}
      </p>
      <InstrumentRule />
      <InstrumentRow
        title="GPU energy today"
        value={kilowattHours(today.energyKwh, today.energySeconds)}
      />
      <InstrumentRow
        title="Power cost today"
        value={
          report.settings.electricityCentsPerKwh == null ? (
            <Button variant="link" size="sm" onClick={onPricePower}>
              Set an electricity price
            </Button>
          ) : (
            dollars(today.powerCost)
          )
        }
      />
      <InstrumentRow
        title="Drawing now"
        value={
          report.wattsNow == null ? '—' : `${Math.round(report.wattsNow)} W`
        }
      />
      <p className="usage-note">
        Each machine’s own GPU reading, added up. The rest of the machine isn’t
        measured, so a wall meter reads higher.
      </p>
    </InstrumentPanel>
  );
}

function Totals({
  figures,
  brief,
}: {
  figures: UsageFigures;
  brief?: boolean;
}) {
  return (
    <div className="usage-rows">
      {!brief && (
        <InstrumentRow title="Tokens" value={count(totalTokens(figures))} />
      )}
      <InstrumentRow title="Read" value={count(figures.inputTokens)} />
      <InstrumentRow
        title="Read from cache"
        value={count(figures.cachedTokens)}
      />
      {figures.cacheUnknownTokens > 0 && (
        <InstrumentRow
          title="Read with no cache count"
          value={count(figures.cacheUnknownTokens)}
        />
      )}
      <InstrumentRow title="Written" value={count(figures.outputTokens)} />
      <InstrumentRow title="Requests" value={count(figures.requests)} />
      <InstrumentRow
        title="Average reading speed"
        value={rate(figures.promptTps)}
      />
      <InstrumentRow
        title="Average writing speed"
        value={rate(figures.decodeTps)}
      />
      {!brief && (
        <>
          <InstrumentRow
            title="On OpenRouter"
            value={cost(figures.cloudCost)}
          />
          <InstrumentRow
            title="GPU energy"
            value={kilowattHours(figures.energyKwh, figures.energySeconds)}
          />
          <InstrumentRow
            title="Power cost"
            value={dollars(figures.powerCost)}
          />
        </>
      )}
    </div>
  );
}

function DayTable({ report }: { report: UsageReport }) {
  const days = [...report.days].reverse();
  return (
    <div className="usage-table-wrap">
      <table className="usage-table">
        <thead>
          <tr>
            <th scope="col">Day</th>
            <th scope="col">Tokens</th>
            <th scope="col">Written</th>
            <th scope="col">On OpenRouter</th>
            <th scope="col">GPU energy</th>
            <th scope="col">Power cost</th>
          </tr>
        </thead>
        <tbody>
          {days.map((d) => (
            <tr key={d.date} data-today={d.date === report.today || undefined}>
              <th scope="row">{dayLabel(d.date)}</th>
              <td>{d.requests ? tokens(totalTokens(d)) : '—'}</td>
              <td>{d.requests ? tokens(d.outputTokens) : '—'}</td>
              <td>{cost(d.cloudCost)}</td>
              <td>{kilowattHours(d.energyKwh, d.energySeconds)}</td>
              <td>{dollars(d.powerCost)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ModelTable({
  report,
  period,
  onPrice,
}: {
  report: UsageReport;
  period: UsagePeriod;
  onPrice: (model: PricedModel) => void;
}) {
  return (
    <div className="usage-table-wrap">
      <table className="usage-table">
        <thead>
          <tr>
            <th scope="col">Model</th>
            <th scope="col">Tokens</th>
            <th scope="col">Written</th>
            <th scope="col">Priced as</th>
            <th scope="col">On OpenRouter</th>
          </tr>
        </thead>
        <tbody>
          {period.byModel.map((m) => {
            const price = m.cloudModel ? report.prices[m.cloudModel] : null;
            return (
              <tr key={m.model}>
                <th scope="row">{m.name}</th>
                <td>{tokens(totalTokens(m))}</td>
                <td>{tokens(m.outputTokens)}</td>
                <td className="usage-priced-as">
                  <span>
                    {price ? price.name : m.cloudModel || 'No cloud price'}
                  </span>
                  <Button variant="link" size="sm" onClick={() => onPrice(m)}>
                    {m.cloudModel ? 'Change' : 'Set price'}
                  </Button>
                </td>
                <td>{cost(m.cloudCost)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function CountingDialog({
  open,
  settings,
  onClose,
  save,
}: {
  open: boolean;
  settings: UsageSettings;
  onClose: () => void;
  save: (changes: UsageChanges) => Promise<void>;
}) {
  const [since, setSince] = useState(settings.since ?? '');
  const [cents, setCents] = useState(
    settings.electricityCentsPerKwh?.toString() ?? '',
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  async function submit() {
    setBusy(true);
    setError('');
    try {
      await save({
        since: since || null,
        electricityCentsPerKwh: cents ? Number(cents) : null,
        timeZone: zone,
      });
      onClose();
    } catch (e) {
      setError(
        e instanceof DeckError
          ? e.message
          : 'The settings were not saved. Try again.',
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) return;
        setSince(settings.since ?? '');
        setCents(settings.electricityCentsPerKwh?.toString() ?? '');
        setError('');
        onClose();
      }}
    >
      <DialogContent className="usage-dialog">
        <DialogHeader>
          <DialogTitle>Edit counting</DialogTitle>
          <DialogDescription>
            Days end at midnight in {zone}, this browser’s time zone.
          </DialogDescription>
        </DialogHeader>
        <form
          className="form-stack"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <label className="field">
            Count from
            <Input
              type="date"
              value={since}
              onChange={(e) => setSince(e.target.value)}
            />
          </label>
          <label className="field">
            Electricity price, cents per kWh
            <Input
              type="number"
              inputMode="decimal"
              min={0.01}
              max={500}
              step={0.01}
              value={cents}
              onChange={(e) => setCents(e.target.value)}
            />
          </label>
          <p className="helper">
            The rate on your power bill, or your state’s average residential
            price from the EIA.
          </p>
          {error && <ErrorBox message={error} />}
          <div className="dialog-actions">
            <Button type="submit" disabled={busy}>
              {busy ? 'Saving…' : 'Save counting'}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function PriceDialog({
  model,
  onClose,
  save,
}: {
  model: PricedModel | null;
  onClose: () => void;
  save: (changes: UsageChanges) => Promise<void>;
}) {
  const [cloud, setCloud] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [shown, setShown] = useState<string | null>(null);
  if (model && shown !== model.model) {
    setShown(model.model);
    setCloud(model.cloudModel ?? '');
    setError('');
  }
  async function submit(value: string | null) {
    if (!model) return;
    setBusy(true);
    setError('');
    try {
      await save({ cloudModels: { [model.model]: value } });
      setShown(null);
      onClose();
    } catch (e) {
      setError(
        e instanceof DeckError
          ? e.message
          : 'The price was not saved. Try again.',
      );
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog
      open={!!model}
      onOpenChange={(next) => {
        if (next) return;
        setShown(null);
        onClose();
      }}
    >
      <DialogContent className="usage-dialog">
        <DialogHeader>
          <DialogTitle>Cloud price for {model?.name}</DialogTitle>
          <DialogDescription>
            Model Deck prices this model’s tokens as the OpenRouter model you
            name, and reads its price once a day.
          </DialogDescription>
        </DialogHeader>
        <form
          className="form-stack"
          onSubmit={(e) => {
            e.preventDefault();
            void submit(cloud.trim());
          }}
        >
          <label className="field">
            OpenRouter model id
            <Input
              value={cloud}
              onChange={(e) => setCloud(e.target.value)}
              placeholder="z-ai/glm-5.3-flash"
              autoComplete="off"
              spellCheck={false}
              required
            />
          </label>
          <p className="helper">
            The id from the model’s page on openrouter.ai. The price is the
            maker’s own, or the one most providers charge.
          </p>
          {error && <ErrorBox message={error} />}
          <div className="dialog-actions">
            {model?.cloudModel && (
              <Button
                type="button"
                variant="ghost"
                disabled={busy}
                onClick={() => void submit(null)}
              >
                Remove price
              </Button>
            )}
            <Button type="submit" disabled={busy}>
              {busy ? 'Reading the price…' : 'Save price'}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}

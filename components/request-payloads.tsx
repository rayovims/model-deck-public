'use client';
import { useState } from 'react';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Choice, CopyButton } from './deck-controls';
import { activeStatus } from '@/lib/deck-api';
import type { RequestDetail } from '@/lib/deck-types';

const PAYLOAD_TABS = ['reply', 'request', 'response', 'events'] as const;
type PayloadTab = (typeof PAYLOAD_TABS)[number];
const TRUNCATED =
  'Large payload preview truncated. Inference uses the full payload.';

function payloadTab(value: unknown) {
  return PAYLOAD_TABS.find((tab) => tab === value) ?? null;
}

function jsonText(value: unknown) {
  return value == null ? '' : JSON.stringify(value, null, 2);
}

function JsonPreview({
  value,
  label,
  truncated = false,
}: {
  value: unknown;
  label: string;
  truncated?: boolean;
}) {
  const text = jsonText(value);
  return (
    <div className="payload-preview">
      <div className="payload-head">
        <strong>{label}</strong>
        {text && (
          <CopyButton value={text} label={'Copy ' + label.toLowerCase()} />
        )}
      </div>
      {truncated && <p className="helper">{TRUNCATED}</p>}
      <pre aria-label={label}>
        {text || 'Waiting for the first response event…'}
      </pre>
    </div>
  );
}

function replyText(response: unknown) {
  if (!response || typeof response !== 'object') return '';
  const body = response as Record<string, unknown>;
  const choices = body.choices;
  if (Array.isArray(choices) && choices[0] && typeof choices[0] === 'object') {
    const choice = choices[0] as {
      message?: { content?: unknown; reasoning_content?: unknown };
      text?: unknown;
    };
    if (typeof choice.message?.content === 'string')
      return choice.message.content;
    if (typeof choice.text === 'string') return choice.text;
  }
  if (Array.isArray(body.content))
    return body.content
      .map((block) =>
        block &&
        typeof block === 'object' &&
        typeof (block as { text?: unknown }).text === 'string'
          ? (block as { text: string }).text
          : '',
      )
      .join('');
  if (typeof body.response === 'string') return body.response;
  const message = body.message as { content?: unknown } | undefined;
  return typeof message?.content === 'string' ? message.content : '';
}

export function RequestPayloads({
  detail,
  defaultTab = 'response',
  layout = 'sheet',
}: {
  detail: RequestDetail;
  defaultTab?: PayloadTab;
  layout?: 'sheet' | 'bench';
}) {
  const [selectedRound, setSelectedRound] = useState('live');
  const [tab, setTab] = useState<PayloadTab>(defaultTab);
  const rounds = detail.details?.rounds || [];
  const round =
    selectedRound === 'live'
      ? rounds.at(-1)
      : rounds.find((r) => r.number === Number(selectedRound));
  if (!round)
    return (
      <p className="helper">
        {detail.source === 'customer'
          ? 'Customer requests retain timing and token counts only.'
          : 'This request has no captured payload. Previews cover personal requests from Chat and connected apps.'}
      </p>
    );
  const reply = replyText(round.response);
  const request = jsonText(round.request);
  const response = jsonText(round.response);
  const responseLabel = round.stream ? 'Assembled response' : 'Response body';
  const waitingReply = round.stream
    ? 'Waiting for the first token…'
    : 'Waiting for the response…';
  const waitingResponse = 'Waiting for the first response event…';
  const changeTab = (value: unknown) => {
    const next = payloadTab(value);
    if (next) setTab(next);
  };
  const calls = rounds.length > 1 && (
    <Choice
      label="Model call"
      value={selectedRound}
      onChange={setSelectedRound}
      options={[
        { value: 'live', label: 'Follow latest call' },
        ...rounds.map((r) => ({
          value: String(r.number),
          label: `Call ${r.number}${r.number > 1 ? ' with tool results' : ''}`,
        })),
      ]}
    />
  );
  const events = round.events.map((event, index) => {
    const number = round.eventCount - round.events.length + index + 1;
    return (
      <JsonPreview
        key={number}
        label={`Event ${number} at ${new Date(event.at * 1000).toLocaleTimeString()}`}
        value={event.data}
      />
    );
  });
  const eventsNote = `${round.eventCount.toLocaleString('en-US')} events received. The latest ${round.events.length} bounded previews are below.`;
  if (layout === 'bench') {
    const streaming = round.stream && activeStatus(detail.status);
    const copy =
      tab === 'reply'
        ? { value: reply, label: 'Copy reply text' }
        : tab === 'request'
          ? { value: request, label: 'Copy request body' }
          : tab === 'response'
            ? { value: response, label: 'Copy ' + responseLabel.toLowerCase() }
            : null;
    return (
      <Tabs value={tab} onValueChange={changeTab} className="bench-tabs">
        <div className="bench-tabs-row">
          <TabsList>
            <TabsTrigger value="reply">Reply</TabsTrigger>
            <TabsTrigger value="request">Request</TabsTrigger>
            <TabsTrigger value="response">Response</TabsTrigger>
            <TabsTrigger value="events">
              Stream events
              <span className="tab-count">
                {round.eventCount.toLocaleString('en-US')}
              </span>
            </TabsTrigger>
          </TabsList>
          <div className="bench-tabs-tools">
            {calls}
            {copy?.value && (
              <CopyButton value={copy.value} label={copy.label} />
            )}
          </div>
        </div>
        <TabsContent value="reply" className="bench-panel">
          <pre className="reply-text" aria-label="Reply text">
            {reply || waitingReply}
            {streaming && reply && (
              <span className="reply-caret" aria-hidden="true" />
            )}
          </pre>
        </TabsContent>
        <TabsContent value="request" className="bench-panel">
          {round.requestTruncated && <p className="helper">{TRUNCATED}</p>}
          <pre aria-label="Request body">
            {request || 'Waiting for the request body…'}
          </pre>
        </TabsContent>
        <TabsContent value="response" className="bench-panel">
          {round.responseTruncated && <p className="helper">{TRUNCATED}</p>}
          <pre aria-label={responseLabel}>{response || waitingResponse}</pre>
        </TabsContent>
        <TabsContent value="events" className="bench-panel bench-events">
          <p className="helper">{eventsNote}</p>
          {events}
          {!round.events.length && (
            <p className="helper">No response events yet.</p>
          )}
        </TabsContent>
      </Tabs>
    );
  }
  return (
    <div className="request-payloads">
      {calls}
      <p className="api-route">
        <code>
          {round.method} {round.endpoint}
        </code>
        <span>
          {round.httpStatus ? `HTTP ${round.httpStatus}` : 'Awaiting headers'}
        </span>
      </p>
      <Tabs value={tab} onValueChange={changeTab} className="insight-tabs">
        <TabsList>
          <TabsTrigger value="reply">Reply</TabsTrigger>
          <TabsTrigger value="request">Request</TabsTrigger>
          <TabsTrigger value="response">Response</TabsTrigger>
          <TabsTrigger value="events">Stream events</TabsTrigger>
        </TabsList>
        <TabsContent value="reply">
          <div className="payload-preview">
            <div className="payload-head">
              <strong>Reply text</strong>
              {reply && <CopyButton value={reply} label="Copy reply text" />}
            </div>
            <pre className="reply-text" aria-label="Reply text">
              {reply || waitingReply}
            </pre>
          </div>
          <p className="helper">
            {round.stream
              ? 'Text joined from the stream as it arrives. Reasoning and tool calls are in Response.'
              : 'Text returned by the runtime.'}
          </p>
        </TabsContent>
        <TabsContent value="request">
          <JsonPreview
            label="Request body"
            value={round.request}
            truncated={round.requestTruncated}
          />
          <p className="helper">
            Effective JSON sent to the model, including saved defaults and tool
            results. Inline images are omitted from this preview.
          </p>
        </TabsContent>
        <TabsContent value="response">
          <JsonPreview
            label={responseLabel}
            value={round.response}
            truncated={round.responseTruncated}
          />
          <p className="helper">
            {round.stream
              ? 'Streaming deltas are joined as they arrive. Chunk count is not a token count.'
              : 'JSON returned by the runtime.'}
          </p>
        </TabsContent>
        <TabsContent value="events">
          <p className="helper">{eventsNote}</p>
          {events}
          {!round.events.length && (
            <p className="helper">No response events yet.</p>
          )}
        </TabsContent>
      </Tabs>
    </div>
  );
}

'use client';
import { ChevronRight } from 'lucide-react';
import { StateMark, type StateForm } from './instruments';
import { sourceUrl } from '@/lib/chat-media';
import { labelStatus } from '@/lib/deck-api';
import type { ToolEvent } from '@/lib/deck-types';

export function SourceLink({ url, title }: { url?: string; title?: string }) {
  const href = sourceUrl(url);
  return href ? (
    <a href={href} target="_blank" rel="noreferrer noopener">
      {title || new URL(href).hostname}
    </a>
  ) : (
    <span>{title || 'Source unavailable'}</span>
  );
}
export function LinkedText({ text }: { text: string }) {
  return (
    <>
      {text
        .split(/(\[[^\]\n]{1,300}\]\(https?:\/\/[^\s)]{1,2048}\))/g)
        .map((part, index) => {
          const link = /^\[([^\]]+)\]\((https?:\/\/[^)]+)\)$/.exec(part);
          return link ? (
            <SourceLink key={index} title={link[1]} url={link[2]} />
          ) : (
            part
          );
        })}
    </>
  );
}
function eventForm(status: string): StateForm {
  return status === 'running'
    ? 'changing'
    : status === 'completed'
      ? 'live'
      : 'unavailable';
}
export function ToolActivity({ events }: { events: ToolEvent[] }) {
  return (
    <div className="tool-activity">
      {events.map((event) => (
        <details key={event.id} className="tool-event">
          <summary>
            <StateMark form={eventForm(event.status)} />
            <span className="tool-event-title">
              {event.name === 'web_search'
                ? 'Search the web'
                : 'Read a web page'}
              {event.arguments?.query ? ': ' + event.arguments.query : ''}
            </span>
            <span className="tool-status">
              {event.status === 'running'
                ? 'Working…'
                : labelStatus(event.status)}
            </span>
            <ChevronRight className="tool-event-chevron" aria-hidden="true" />
          </summary>
          <div className="tool-result">
            {event.arguments?.url && <SourceLink url={event.arguments.url} />}
            {event.result?.error && (
              <p className="tool-error">{event.result.error}</p>
            )}
            {event.result?.results?.map((source, index) => (
              <div className="web-source" key={index + ':' + source.url}>
                <SourceLink url={source.url} title={source.title} />
                <p>{source.description}</p>
              </div>
            ))}
            {event.result?.url && (
              <SourceLink url={event.result.url} title={event.result.title} />
            )}
            {event.result?.text && (
              <p>
                {event.result.text.slice(0, 1200)}
                {event.result.text.length > 1200 ? '…' : ''}
              </p>
            )}
            {event.status === 'cancelled' && <p>The web call was stopped.</p>}
          </div>
        </details>
      ))}
    </div>
  );
}

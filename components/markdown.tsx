'use client';
import { memo, useRef } from 'react';
import ReactMarkdown, { type Components, type Options } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { sourceUrl } from '@/lib/chat-media';
import { SourceLink } from './chat-tools';
import { CopyButton } from './deck-controls';

// Replies quote sizes such as "~40 GB to ~80 GB"; only a double tilde strikes
// text through.
const remarkPlugins: Options['remarkPlugins'] = [
  [remarkGfm, { singleTilde: false }],
];

const components: Components = {
  a: ({ href, node, children }) => {
    if (!href) return <span>{children}</span>;
    // A linked image would render its own link inside this one and hide the
    // outer target, so its alt text labels the outer link instead.
    const image = node?.children.find(
      (child) => child.type === 'element' && child.tagName === 'img',
    );
    return (
      <a href={href} target="_blank" rel="noreferrer noopener">
        {image?.type === 'element'
          ? String(image.properties.alt || '') || new URL(href).hostname
          : children}
      </a>
    );
  },
  // Remote images never load in the owner's browser; they show as links.
  img: ({ src, alt }) => (
    <SourceLink url={typeof src === 'string' ? src : undefined} title={alt} />
  ),
  pre: ({ node }) => {
    const code = node?.children[0];
    const element = code?.type === 'element' ? code : undefined;
    const classes = element?.properties.className;
    const language = Array.isArray(classes)
      ? classes
          .map(String)
          .find((name) => name.startsWith('language-'))
          ?.slice('language-'.length)
      : undefined;
    const source = (element?.children || [])
      .map((child) => (child.type === 'text' ? child.value : ''))
      .join('')
      .replace(/\n$/, '');
    return (
      <div className="code-block">
        <div>
          <span>{language || 'Code'}</span>
          <CopyButton value={source} label="Copy code" />
        </div>
        <pre>
          <code>{source}</code>
        </pre>
      </div>
    );
  },
  table: ({ children }) => (
    <div className="table-scroll">
      <table>{children}</table>
    </div>
  ),
};

const RenderedMarkdown = memo(function RenderedMarkdown({
  content,
}: {
  content: string;
}) {
  return (
    <div className="markdown">
      <ReactMarkdown
        remarkPlugins={remarkPlugins}
        components={components}
        urlTransform={sourceUrl}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
});

// Parsing is synchronous and grows with the text, so a running reply over
// 20,000 characters re-parses only after about 2,000 more characters or 1.5 s.
export function Markdown({
  content,
  running = false,
}: {
  content: string;
  running?: boolean;
}) {
  const parsed = useRef({ content, at: 0 });
  if (
    parsed.current.content !== content &&
    (!running ||
      content.length <= 20000 ||
      content.length - parsed.current.content.length >= 2000 ||
      Date.now() - parsed.current.at >= 1500)
  )
    parsed.current = { content, at: Date.now() };
  return <RenderedMarkdown content={parsed.current.content} />;
}

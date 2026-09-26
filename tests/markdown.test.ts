import { test } from 'node:test';
import assert from 'node:assert/strict';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { Markdown } from '../components/markdown';

function render(content: string) {
  return renderToStaticMarkup(React.createElement(Markdown, { content }));
}

void test('replies render headings, emphasis and lists', () => {
  const html = render(
    '## Load plan\n\n**Unload** the draft model first.\n\n- Spark 1\n- Spark 2\n\n1. Load\n2. Chat',
  );
  assert.match(html, /<h2>Load plan<\/h2>/);
  assert.match(html, /<strong>Unload<\/strong> the draft model first\./);
  assert.match(html, /<ul>\s*<li>Spark 1<\/li>\s*<li>Spark 2<\/li>\s*<\/ul>/);
  assert.match(html, /<ol>\s*<li>Load<\/li>\s*<li>Chat<\/li>\s*<\/ol>/);
});

void test('GFM tables sit in a horizontally scrollable wrapper', () => {
  const html = render(
    '| Machine | Memory |\n| --- | --- |\n| Spark 1 | 121 GiB |',
  );
  assert.match(html, /<div class="table-scroll"><table>/);
  assert.match(html, /<th>Machine<\/th>/);
  assert.match(html, /<td>Spark 1<\/td>\s*<td>121 GiB<\/td>/);
});

void test('fenced code keeps the code block markup with its language', () => {
  const html = render(
    'Start it with:\n\n```bash\nllama-server --metrics\n```\n',
  );
  assert.match(html, /<div class="code-block"><div><span>bash<\/span>/);
  assert.match(html, /aria-label="Copy code"/);
  assert.match(html, /<pre><code>llama-server --metrics<\/code><\/pre>/);
});

void test('an unclosed fence while streaming stays code', () => {
  const html = render(
    'Here is the loop:\n\n```python\nfor machine in machines:\n    print(machine)',
  );
  assert.match(html, /<span>python<\/span>/);
  assert.match(
    html,
    /<code>for machine in machines:\n {4}print\(machine\)<\/code>/,
  );
});

void test('single tildes around sizes are not strikethrough', () => {
  const html = render('Memory grows from ~40 GB to ~80 GB.');
  assert.doesNotMatch(html, /<del>/);
  assert.match(html, /~40 GB to ~80 GB/);
});

void test('refused link targets render without an href', () => {
  const html = render(
    '[Run this](javascript:alert(1)) or read [the docs](https://example.org/docs).',
  );
  assert.doesNotMatch(html, /javascript:/);
  assert.match(html, /<span>Run this<\/span>/);
  assert.match(
    html,
    /<a href="https:\/\/example.org\/docs" target="_blank" rel="noreferrer noopener">the docs<\/a>/,
  );
});

void test('images show as links instead of loading', () => {
  const html = render('![Memory chart](https://example.org/chart.png)');
  assert.doesNotMatch(html, /<img/);
  assert.match(
    html,
    /<a href="https:\/\/example.org\/chart.png" target="_blank" rel="noreferrer noopener">Memory chart<\/a>/,
  );
});

void test('a linked image renders one link to the outer target', () => {
  const html = render(
    '[![Build](https://img.shields.io/x.svg)](https://github.com/x)',
  );
  assert.equal(html.match(/<a /g)?.length, 1);
  assert.match(
    html,
    /<a href="https:\/\/github.com\/x" target="_blank" rel="noreferrer noopener">Build<\/a>/,
  );
  assert.match(
    render('[![](https://img.shields.io/x.svg)](https://github.com/x)'),
    /<a href="https:\/\/github.com\/x" [^>]*>github.com<\/a>/,
  );
});

void test('raw HTML such as think tags shows as text', () => {
  const html = render('<think>\nCheck the context size.\n</think>\n\nUse 32K.');
  assert.doesNotMatch(html, /<think>/);
  assert.match(html, /&lt;think&gt;/);
  assert.match(html, /<p>Use 32K\.<\/p>/);
});

import { mkdir, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import sharp from 'sharp';
import { MARK_COLORS, MARK_DECK, MARK_LOADED } from '../lib/brand.ts';

const root = fileURLToPath(new URL('../', import.meta.url));
const paths = `<path fill="${MARK_COLORS.deck}" d="${MARK_DECK}"/>
<path fill="${MARK_COLORS.loaded}" fill-rule="evenodd" d="${MARK_LOADED}"/>`;
const svg = (viewBox, content) =>
  `<svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox}">
<title>Model Deck</title>
${content}
</svg>\n`;
const mark = svg('0 0 100 100', paths);
const icon = (small = false) =>
  svg(
    '0 0 100 100',
    `<rect width="100" height="100" rx="${small ? 22 : 0}" fill="${MARK_COLORS.ground}"/>
<g transform="translate(50 50) scale(${small ? 0.74 : 0.6}) translate(-50 -50)">
${paths}
</g>`,
  );
await mkdir(root + 'public/brand', { recursive: true });
await writeFile(root + 'public/brand/model-deck-mark.svg', mark);
await writeFile(
  root + 'public/brand/model-deck-symbol.svg',
  svg(
    '0 0 100 100',
    `<path fill="currentColor" d="${MARK_DECK}"/>
<path fill="currentColor" fill-rule="evenodd" d="${MARK_LOADED}"/>`,
  ),
);
await writeFile(root + 'public/brand/model-deck-icon.svg', icon());
await writeFile(root + 'public/favicon.svg', icon(true));

async function png(source, size, output, opaque = false) {
  let pipeline = sharp(Buffer.from(source), { density: 768 })
    .resize(size, size)
    .toColourspace('srgb');
  if (opaque) {
    pipeline = pipeline
      .flatten({ background: MARK_COLORS.ground })
      .removeAlpha();
  }
  const result = await pipeline.png().toBuffer();
  await writeFile(root + output, result);
  return result;
}

await png(icon(), 1024, 'public/brand/model-deck-icon-1024.png', true);
await png(icon(), 180, 'public/apple-touch-icon.png', true);
const sizes = [16, 32, 48];
const entries = [];
for (const size of sizes) {
  entries.push(await png(icon(true), size, `public/brand/favicon-${size}.png`));
}

const header = Buffer.alloc(6 + sizes.length * 16);
header.writeUInt16LE(1, 2);
header.writeUInt16LE(sizes.length, 4);
let offset = header.length;
for (const [index, size] of sizes.entries()) {
  const entry = 6 + index * 16;
  header[entry] = size;
  header[entry + 1] = size;
  header.writeUInt16LE(1, entry + 4);
  header.writeUInt16LE(32, entry + 6);
  header.writeUInt32LE(entries[index].length, entry + 8);
  header.writeUInt32LE(offset, entry + 12);
  offset += entries[index].length;
}
await writeFile(
  root + 'public/favicon.ico',
  Buffer.concat([header, ...entries]),
);
console.log('Generated vector, browser, touch, and native icon assets.');

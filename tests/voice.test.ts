import assert from 'node:assert/strict';
import { test } from 'node:test';
import { permittedPath } from '../lib/proxy-policy';
import {
  base64,
  chosenTake,
  encodeWav,
  scriptText,
  voiceMediaPath,
  voicePath,
  voiceUrl,
  wrapWords,
  type Script,
  type ScriptLine,
  type Take,
} from '../lib/voice';

const a = 'a'.repeat(24),
  b = 'b'.repeat(24),
  c = 'c'.repeat(24);

void test('voice routes expose only scoped owner operations and audio', () => {
  for (const [method, path] of [
    ['GET', 'voice'],
    ['GET', `voice/scripts/${a}`],
    ['GET', `voice/takes/${a}`],
    ['GET', `voice/voices/${a}/sample`],
    ['GET', `voice/scripts/${a}/export`],
    ['POST', 'voice/voices'],
    ['POST', 'voice/scripts'],
    ['POST', `voice/scripts/${a}/lines/${b}/takes`],
    ['PUT', `voice/voices/${a}`],
    ['PUT', `voice/scripts/${a}`],
    ['PUT', `voice/scripts/${a}/lines/${b}`],
    ['DELETE', `voice/voices/${a}`],
    ['DELETE', `voice/scripts/${a}`],
    ['DELETE', `voice/scripts/${a}/lines/${b}/takes/${c}`],
  ]) {
    assert(voicePath(method, path), method + ' ' + path);
    assert(permittedPath(method, path), method + ' ' + path);
  }
  for (const [method, path] of [
    ['POST', 'voice'],
    ['GET', 'voice/voices'],
    ['DELETE', `voice/takes/${a}`],
    ['POST', `voice/scripts/${a}/export`],
    ['GET', `voice/takes/${a}/../secret`],
    ['GET', 'voice/takes/short'],
    ['PUT', `voice/scripts/${a}/lines/${b}/takes`],
    ['GET', 'https://example.com/voice/takes/' + a],
  ]) {
    assert(!voicePath(method, path), method + ' ' + path);
    assert(!permittedPath(method, path), method + ' ' + path);
  }
  assert(voiceMediaPath('GET', `voice/takes/${a}`));
  assert(!voiceMediaPath('GET', `voice/scripts/${a}`));
  assert.equal(voiceUrl(`voice/takes/${a}`), `/api/deck/voice/takes/${a}`);
  assert.equal(voiceUrl(`voice/scripts/${a}`), undefined);
});

void test('word tags wrap the selected words and leave the spaces around them', () => {
  const text = 'It is going to blow up.';
  assert.deepEqual(wrapWords(text, 14, 20, 'emphasis'), {
    text: 'It is going to <emphasis>blow</emphasis> up.',
    start: 15,
    end: 40,
  });
  assert.equal(wrapWords(text, 5, 5, 'whisper'), null);
  assert.equal(wrapWords(text, 2, 3, 'whisper'), null);
});

function take(id: string, state: Take['state']): Take {
  return {
    id,
    state,
    model: 'drama-3',
    text: 'Hello.',
    direction: '',
    keep: null,
    seconds: state === 'ready' ? 1 : null,
    error: null,
    createdAt: 0,
  };
}

void test('export uses the picked take, else the newest finished one', () => {
  const line: ScriptLine = {
    id: a,
    text: 'Hello.',
    direction: '',
    picked: null,
    takes: [take(a, 'ready'), take(b, 'ready'), take(c, 'failed')],
  };
  assert.equal(chosenTake(line)?.id, b);
  assert.equal(chosenTake({ ...line, picked: a })?.id, a);
  assert.equal(chosenTake({ ...line, picked: c })?.id, b);
  assert.equal(
    chosenTake({ ...line, takes: [take(c, 'rendering')] }),
    undefined,
  );
  const script: Script = {
    id: a,
    title: 'Intro',
    voice: null,
    lines: [line, { ...line, id: b, text: 'Second.' }],
    createdAt: 0,
    updatedAt: 0,
  };
  assert.equal(scriptText(script), 'Hello.\nSecond.');
});

void test('samples encode as mono 16-bit PCM WAV with clipped peaks', () => {
  const wav = new DataView(encodeWav(new Float32Array([0, 1, -1, 2]), 44100));
  const text = (offset: number, length: number) =>
    String.fromCharCode(...new Uint8Array(wav.buffer, offset, length).values());
  assert.equal(text(0, 4), 'RIFF');
  assert.equal(text(8, 8), 'WAVEfmt ');
  assert.equal(wav.getUint16(22, true), 1);
  assert.equal(wav.getUint32(24, true), 44100);
  assert.equal(wav.getUint16(34, true), 16);
  assert.equal(wav.getUint32(40, true), 8);
  assert.deepEqual(
    [0, 1, 2, 3].map((i) => wav.getInt16(44 + i * 2, true)),
    [0, 32767, -32768, 32767],
  );
  assert.equal(base64(new Uint8Array([82, 73, 70, 70]).buffer), 'UklGRg==');
});

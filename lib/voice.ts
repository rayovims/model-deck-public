export type SavedVoice = {
  id: string;
  name: string;
  transcript: string;
  consent: boolean;
  seconds: number;
  createdAt: number;
};
export type Take = {
  id: string;
  state: 'rendering' | 'ready' | 'failed';
  model: string;
  text: string;
  direction: string;
  keep: string | null;
  seconds: number | null;
  error: string | null;
  createdAt: number;
};
export type ScriptLine = {
  id: string;
  text: string;
  direction: string;
  picked: string | null;
  takes: Take[];
};
export type Script = {
  id: string;
  title: string;
  voice: string | null;
  lines: ScriptLine[];
  createdAt: number;
  updatedAt: number;
};
export type ScriptSummary = {
  id: string;
  title: string;
  voice: string | null;
  lines: number;
  updatedAt: number;
};
export type VoiceIndex = {
  voices: SavedVoice[];
  scripts: ScriptSummary[];
  passage: string;
  wordTags: string[];
  sampleSeconds: [number, number];
};

const ID = '[a-f0-9]{24}';
const MEDIA = new RegExp(
  `^voice/(takes/${ID}|voices/${ID}/sample|scripts/${ID}/export)$`,
);
const ROUTES: Record<string, RegExp> = {
  GET: new RegExp(`^voice(/scripts/${ID})?$`),
  POST: new RegExp(`^voice/(voices|scripts|scripts/${ID}/lines/${ID}/takes)$`),
  PUT: new RegExp(`^voice/(voices/${ID}|scripts/${ID}(/lines/${ID})?)$`),
  DELETE: new RegExp(
    `^voice/(voices/${ID}|scripts/${ID}(/lines/${ID}/takes/${ID})?)$`,
  ),
};

// Recorded and rendered audio streams through the proxy as it is.
export function voiceMediaPath(method: string, path: string) {
  return method === 'GET' && MEDIA.test(path);
}
export function voicePath(method: string, path: string) {
  return voiceMediaPath(method, path) || !!ROUTES[method]?.test(path);
}
export function voiceUrl(path: string) {
  return voiceMediaPath('GET', path) ? '/api/deck/' + path : undefined;
}

export function chosenTake(line: ScriptLine) {
  const ready = line.takes.filter((t) => t.state === 'ready');
  return ready.find((t) => t.id === line.picked) ?? ready.at(-1);
}
export function scriptText(script: Script) {
  return script.lines.map((l) => l.text).join('\n');
}
// Wraps the selected words in a paired word tag, as Drama 3 reads them.
export function wrapWords(
  text: string,
  start: number,
  end: number,
  tag: string,
) {
  const words = text.slice(start, end);
  if (!words.trim()) return null;
  const lead = words.length - words.trimStart().length;
  const tail = words.length - words.trimEnd().length;
  const from = start + lead,
    to = end - tail;
  return {
    text: `${text.slice(0, from)}<${tag}>${text.slice(from, to)}</${tag}>${text.slice(to)}`,
    start: from,
    end: to + tag.length * 2 + 5,
  };
}
export function encodeWav(samples: Float32Array, rate: number) {
  const view = new DataView(new ArrayBuffer(44 + samples.length * 2));
  const text = (offset: number, value: string) => {
    for (let i = 0; i < value.length; i++)
      view.setUint8(offset + i, value.charCodeAt(i));
  };
  text(0, 'RIFF');
  view.setUint32(4, 36 + samples.length * 2, true);
  text(8, 'WAVE');
  text(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  text(36, 'data');
  view.setUint32(40, samples.length * 2, true);
  samples.forEach((sample, i) => {
    const clipped = Math.max(-1, Math.min(1, sample));
    view.setInt16(
      44 + i * 2,
      clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff,
      true,
    );
  });
  return view.buffer;
}
export function base64(buffer: ArrayBuffer) {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000)
    binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(binary);
}

export const SAMPLE_RATE = 44100;
// Any recording or file the browser can decode becomes mono 16-bit WAV at
// 44.1 kHz, the format the server stores and the model encodes.
export async function sampleWav(source: Blob) {
  const context = new AudioContext();
  let decoded: AudioBuffer;
  try {
    decoded = await context.decodeAudioData(await source.arrayBuffer());
  } catch {
    throw new Error(
      'This audio could not be read. Record again, or choose a WAV, MP3 or M4A file.',
    );
  } finally {
    void context.close();
  }
  const offline = new OfflineAudioContext(
    1,
    Math.ceil(decoded.duration * SAMPLE_RATE),
    SAMPLE_RATE,
  );
  const player = offline.createBufferSource();
  player.buffer = decoded;
  player.connect(offline.destination);
  player.start();
  const mono = (await offline.startRendering()).getChannelData(0);
  return {
    seconds: decoded.duration,
    wav: encodeWav(mono, SAMPLE_RATE),
  };
}

import type { ChatImage } from './deck-types';

// Replies can quote fetched pages, so a link the owner clicks must not reach
// this machine, the LAN or an intranet name.
function publicHost(hostname: string) {
  const host = hostname.toLowerCase().replace(/\.$/, '');
  if (host.startsWith('[')) return /^\[[23][0-9a-f]{0,3}:/.test(host);
  const ipv4 = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(host);
  if (ipv4) {
    const [a, b] = [Number(ipv4[1]), Number(ipv4[2])];
    return !(
      a === 0 ||
      a === 10 ||
      a === 127 ||
      a >= 224 ||
      (a === 100 && b >= 64 && b <= 127) ||
      (a === 169 && b === 254) ||
      (a === 172 && b >= 16 && b <= 31) ||
      (a === 192 && b === 168)
    );
  }
  return (
    host.includes('.') &&
    !/(^|\.)(localhost|local|internal|lan|home\.arpa)$/.test(host)
  );
}

export function sourceUrl(value: string | undefined) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return ['https:', 'http:'].includes(url.protocol) &&
      !url.username &&
      !url.password &&
      publicHost(url.hostname)
      ? url.href
      : null;
  } catch {
    return null;
  }
}

export async function prepareImage(file: File): Promise<ChatImage> {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type))
    throw new Error('Choose PNG, JPEG, or WebP images.');
  if (file.size > 20 * 1024 * 1024)
    throw new Error('Choose an image smaller than 20 MB.');
  const url = URL.createObjectURL(file);
  try {
    const picture = new Image();
    picture.src = url;
    await picture.decode();
    if (
      !picture.naturalWidth ||
      picture.naturalWidth * picture.naturalHeight > 64_000_000
    )
      throw new Error('Choose an image up to 64 megapixels.');
    const canvas = document.createElement('canvas');
    const scale = Math.min(
      1,
      1536 / Math.max(picture.naturalWidth, picture.naturalHeight),
    );
    canvas.width = Math.max(1, Math.round(picture.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(picture.naturalHeight * scale));
    const context = canvas.getContext('2d');
    if (!context) throw new Error('This browser could not prepare the image.');
    context.fillStyle = '#fff';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(picture, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.86, 0.7, 0.5, 0.3]) {
      const dataUrl = canvas.toDataURL('image/jpeg', quality);
      if (dataUrl.length < (1024 * 1024 * 4) / 3)
        return { name: file.name.slice(0, 160) || 'Image', dataUrl };
    }
    throw new Error(
      'This image is too detailed. Crop it or choose a smaller image.',
    );
  } finally {
    URL.revokeObjectURL(url);
  }
}

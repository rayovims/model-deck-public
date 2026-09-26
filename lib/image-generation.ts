export type GenerationModel = {
  id: string;
  name: string;
  kind: 'image' | 'video';
  acceptsImage: boolean;
};
export type GenerationStorage = {
  id: string;
  machine: string;
  name: string;
  checkedAt: number;
  groups: { name: string; bytes: number; files: number }[];
  problem: string | null;
};
export type ImageInstance = {
  id: string;
  machine: string;
  name: string;
  online: boolean;
  running: number | null;
  queued: number | null;
  canStart: boolean;
  canStop: boolean;
  problem: string | null;
  models?: GenerationModel[];
  checkpoints: string[];
  workflows: { id: string; name: string; fields: string[] }[];
  devices: {
    name: string;
    vram_total?: number;
    vram_free?: number;
    torch_vram_total?: number;
    torch_vram_free?: number;
  }[];
};
export type ImageJob = {
  id: string;
  instance: string;
  machine: string;
  prompt: string;
  seed: number;
  workflow: string;
  createdAt: number;
  status: string;
  error: string | null;
  images: string[];
  media?: { path: string; kind: 'image' | 'video' }[];
  kind?: 'image' | 'video';
  model?: string;
};
export type ImageIndex = {
  instances: ImageInstance[];
  jobs: ImageJob[];
  storage?: GenerationStorage[];
};
export function imageMediaPath(method: string, path: string) {
  return (
    method === 'GET' &&
    /^images\/jobs\/[a-f0-9]{24}\/files\/\d{1,2}$/.test(path)
  );
}
export function imagePath(method: string, path: string) {
  return (
    imageMediaPath(method, path) ||
    (method === 'GET' && path === 'images') ||
    (method === 'POST' &&
      (path === 'images/jobs' ||
        /^images\/instances\/[a-z0-9][a-z0-9-]{1,63}\/(start|stop|free)$/.test(
          path,
        )))
  );
}
export function imageUrl(path: string) {
  return imageMediaPath('GET', path) ? '/api/deck/' + path : undefined;
}

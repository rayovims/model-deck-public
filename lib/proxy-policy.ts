import { imagePath } from './image-generation';
import { voicePath } from './voice';
export class PolicyError extends Error {
  constructor(
    message: string,
    public status: number,
  ) {
    super(message);
  }
}
const STUDIO_NAME = '[A-Za-z0-9][A-Za-z0-9_-]{0,47}';
const STUDIO_FILE =
  '(?!(?:.*/)?\\.{1,2}(?:/|$))[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)*';
const STUDIO_MEDIA = new RegExp(
  `^studio/(?:(?:file|thumb)/${STUDIO_NAME}/${STUDIO_FILE}|poster/${STUDIO_NAME})$`,
);
// Studio images and videos stream through as they are, with Range for seeking.
export function studioMediaPath(method: string, path: string) {
  return method === 'GET' && path.length <= 320 && STUDIO_MEDIA.test(path);
}
export function permittedPath(method: string, path: string) {
  if (imagePath(method, path)) return true;
  if (voicePath(method, path)) return true;
  if (studioMediaPath(method, path)) return true;
  if (
    method === 'GET' &&
    new RegExp(`^studio/(projects(/${STUDIO_NAME})?|job|machines)$`).test(path)
  )
    return true;
  if (
    method === 'POST' &&
    new RegExp(
      `^studio/(projects/${STUDIO_NAME}/run|job/stop|deepseek/(start|stop))$`,
    ).test(path)
  )
    return true;
  if (
    method === 'GET' &&
    /^orchestration(?:\/tasks\/[a-f0-9]{24})?$/.test(path)
  )
    return true;
  if (
    method === 'POST' &&
    /^orchestration\/(projects|tasks(?:\/[a-f0-9]{24}\/(stop|retry|guidance))?)$/.test(
      path,
    )
  )
    return true;
  if (method === 'GET')
    return /^(sessions|state|usage|storage|hub\/search|hub\/repository|requests|requests\/[a-f0-9]{24}|chats|chats\/[a-f0-9]{24})$/.test(
      path,
    );
  if (method === 'POST')
    return /^(sessions|storage\/(preview-delete|delete)|downloads|downloads\/[a-f0-9]{24}\/(pause|resume|retry|cancel)|models\/(load|unload|configure|remove-profile|tune)|machines\/[a-z0-9][a-z0-9-]{1,31}\/(wake|sleep)|chats|chats\/[a-f0-9]{24}\/(messages|stop)|recovery\/resume)$/.test(
      path,
    );
  if (method === 'DELETE')
    return /^(sessions|requests|chats\/[a-f0-9]{24}|(artifacts|downloads)\/[a-f0-9]{24})$/.test(
      path,
    );
  return (
    method === 'PUT' &&
    /^(settings\/(huggingface|brave)|usage\/settings|models\/settings|chats\/[a-f0-9]{24}\/settings)$/.test(
      path,
    )
  );
}
export function authorize(
  email: string | null,
  owner: string,
  request: Request,
  siteOrigin: string,
  name: string,
) {
  if (!email)
    throw new PolicyError(`Sign in to your private ${name} workspace.`, 401);
  if (
    !owner.trim() ||
    email.trim().toLowerCase() !== owner.trim().toLowerCase()
  )
    throw new PolicyError(
      'This workspace is available only to its owner.',
      403,
    );
  if (request.method !== 'GET') {
    const origin = request.headers.get('origin');
    const expected = siteOrigin || new URL(request.url).origin;
    if (origin !== expected)
      throw new PolicyError(`Refresh ${name} and try the action again.`, 403);
    if (
      request.method !== 'DELETE' &&
      !request.headers.get('content-type')?.startsWith('application/json')
    )
      throw new PolicyError('Send a JSON request.', 415);
  }
}
// Upstream 401 and 403 concern the bridge credential, not the owner session,
// so the guard's "Authentication required." would send the owner to sign in.
export function upstreamError(
  status: number,
  message: string | undefined,
  name: string,
) {
  if (status === 401 || status === 403)
    return {
      status: 502,
      message: `The server rejected ${name}’s bridge credential. Set MODEL_DECK_BRIDGE_KEY to the server’s MODEL_DECK_API_KEY.`,
    };
  return {
    status,
    message: message || 'The machine rejected this operation.',
  };
}
export async function boundedBody(request: Request, maximum = 8 * 1024 * 1024) {
  const reader = request.body?.getReader();
  if (!reader) throw new PolicyError('Send a JSON body.', 400);
  const chunks: Uint8Array[] = [];
  let length = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    length += value.byteLength;
    if (length > maximum) {
      await reader.cancel();
      throw new PolicyError('This request is too large.', 413);
    }
    chunks.push(value);
  }
  const result = new Uint8Array(length);
  let offset = 0;
  for (const chunk of chunks) {
    result.set(chunk, offset);
    offset += chunk.length;
  }
  const text = new TextDecoder().decode(result);
  try {
    const value = JSON.parse(text);
    if (!value || typeof value !== 'object' || Array.isArray(value))
      throw new Error();
  } catch {
    throw new PolicyError('Send a valid JSON object.', 400);
  }
  return text;
}

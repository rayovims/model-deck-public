// Shared by sign-in UI and the server. Never redirect to another host or
// back into an authentication/API route after signing in.
export function authReturnTo(value: unknown): string {
  if (typeof value !== 'string' || !value.startsWith('/')) return '/';
  try {
    const url = new URL(value, 'https://app.local');
    const path = decodeURIComponent(url.pathname);
    if (
      url.origin !== 'https://app.local' ||
      path.includes('\\') ||
      Array.from(path).some((char) => char.charCodeAt(0) < 32) ||
      path.startsWith('//') ||
      /^\/(?:api|sign-in|signin-with-chatgpt|signout-with-chatgpt|callback)(?:\/|$)/.test(
        path,
      )
    )
      return '/';
    return url.pathname + url.search + url.hash;
  } catch {
    return '/';
  }
}

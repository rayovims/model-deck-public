'use client';
/* oxlint-disable next/no-html-link-for-pages */
import { useEffect, useRef, useState } from 'react';
import { LogOut } from 'lucide-react';
import { Button, buttonVariants } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { BrandMark } from '@/components/instruments';
import { authReturnTo } from '@/lib/auth-paths';
import { useProductName } from '@/components/product-name';

const providerErrors: Record<string, string> = {
  google_expired: 'Google sign-in expired. Start again below.',
  google_cancelled:
    'Google sign-in was cancelled. Choose an option to try again.',
  google_failed:
    'Google sign-in could not be completed. Try again or use an email link.',
  google_email: 'Use an email link to verify this email address.',
  owner_only:
    'This workspace is available only to its owner. Use your owner account.',
};

async function authRequest(path: string, body: unknown) {
  const response = await fetch('/api/auth/' + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(15000),
  });
  const data = (await response.json().catch(() => null)) as {
    error?: string;
    message?: string;
    redirect?: string;
  } | null;
  if (!response.ok || !data)
    throw new Error(
      data?.error || 'Sign-in could not be completed. Try again.',
    );
  return data;
}

export function LogoutButton() {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  return (
    <div>
      <Button
        variant="secondary"
        disabled={pending}
        onClick={async () => {
          setPending(true);
          setError('');
          try {
            const data = await authRequest('logout', {});
            if (!data.redirect)
              throw new Error('Sign-out could not be completed. Try again.');
            window.location.assign(data.redirect);
          } catch {
            setError(
              'Sign-out could not be completed. Check your connection and try again.',
            );
            setPending(false);
          }
        }}
      >
        <LogOut aria-hidden="true" />
        {pending ? 'Signing out…' : 'Sign out'}
      </Button>
      {error && (
        <p role="alert" className="helper">
          {error}
        </p>
      )}
    </div>
  );
}

type Options = { google: boolean; magicLink: boolean; origin: string };
export function AuthPanel({
  confirm = false,
  ownerOnly = false,
  unavailable = false,
  chatgpt = false,
}: {
  confirm?: boolean;
  ownerOnly?: boolean;
  unavailable?: boolean;
  // ChatGPT sign-in exists only where OpenAI Sites serves its endpoints.
  chatgpt?: boolean;
}) {
  const appName = useProductName();
  const [email, setEmail] = useState('');
  const [options, setOptions] = useState<Options | null>(null);
  const [optionsError, setOptionsError] = useState(false);
  const [reload, setReload] = useState(0);
  const [returnTo, setReturnTo] = useState('/');
  const [token, setToken] = useState('');
  const tokenRead = useRef(false);
  const [ready, setReady] = useState(false);
  const [pending, setPending] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState(
    ownerOnly
      ? providerErrors.owner_only
      : unavailable
        ? 'Your session could not be checked. Try signing in again.'
        : '',
  );
  useEffect(() => {
    const query = new URLSearchParams(window.location.search);
    setReturnTo(
      authReturnTo(
        query.get('return_to') ||
          (window.location.pathname === '/'
            ? window.location.search
              ? '/' + window.location.search
              : '/'
            : '/'),
      ),
    );
    if (confirm && !tokenRead.current) {
      tokenRead.current = true;
      setToken(
        new URLSearchParams(window.location.hash.slice(1)).get('token') || '',
      );
      // Keep the credential only in this page's memory after opening the link.
      window.history.replaceState(null, '', window.location.pathname);
    }
    if (providerErrors[query.get('error') || ''])
      setError(providerErrors[query.get('error')!]);
    setReady(true);
  }, [confirm]);
  useEffect(() => {
    if (confirm) return;
    const controller = new AbortController();
    setOptionsError(false);
    void fetch('/api/auth/options', {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]),
    })
      .then(async (response) => {
        if (!response.ok) throw new Error();
        const data = (await response.json()) as Options;
        if (
          typeof data.google !== 'boolean' ||
          typeof data.magicLink !== 'boolean' ||
          typeof data.origin !== 'string'
        )
          throw new Error();
        // Host-only cookies must be created on the configured canonical origin.
        if (data.origin !== window.location.origin) {
          const destination = new URL('/sign-in', data.origin);
          destination.search = window.location.search;
          window.location.replace(destination.href);
          return;
        }
        setOptions(data);
      })
      .catch(() => {
        if (!controller.signal.aborted) setOptionsError(true);
      });
    return () => controller.abort();
  }, [confirm, reload]);
  async function act(path: string, body: unknown) {
    setPending(path);
    setError('');
    try {
      const data = await authRequest(path, body);
      if (data.redirect) window.location.replace(data.redirect);
      else {
        setMessage(data.message || 'Check your inbox.');
        setPending('');
      }
    } catch (cause) {
      setError(
        cause instanceof Error &&
          cause.name !== 'TimeoutError' &&
          cause.name !== 'TypeError'
          ? cause.message
          : 'The connection was interrupted. Check your connection and try again.',
      );
      setPending('');
    }
  }
  const validToken = /^[a-f0-9]{64}$/.test(token);
  return (
    <main className="auth-page">
      <section className="auth-panel" aria-labelledby="auth-title">
        <div className="auth-brand">
          <BrandMark />
          <span>{appName}</span>
        </div>
        <h1 id="auth-title">
          {confirm ? 'Confirm sign-in' : 'Sign in to ' + appName}
        </h1>
        <p className="auth-intro">
          {confirm
            ? 'Choose Sign me in to open your workspace.'
            : 'Your models, machines and conversations. Owner access only.'}
        </p>
        {error && (
          <p role="alert" className="auth-notice">
            {error}
          </p>
        )}
        {confirm ? (
          <div className="auth-actions">
            {ready && !validToken ? (
              <p role="alert">
                This sign-in link is incomplete. Request a new one below.
              </p>
            ) : (
              <Button
                disabled={!ready || !validToken || !!pending}
                onClick={() => void act('verify', { token })}
              >
                {pending ? 'Signing in…' : 'Sign me in'}
              </Button>
            )}
            <a
              href="/sign-in"
              className={buttonVariants({ variant: 'secondary' })}
            >
              Request a new sign-in link
            </a>
          </div>
        ) : (
          <>
            {(options?.google || chatgpt) && (
              <>
                <div className="auth-actions">
                  {options?.google && (
                    <a
                      href={
                        '/api/auth/google/start?' +
                        new URLSearchParams({ return_to: returnTo })
                      }
                      target="_top"
                      className={buttonVariants({ variant: 'secondary' })}
                    >
                      Continue with Google
                    </a>
                  )}
                  {chatgpt && (
                    <Button
                      variant="secondary"
                      disabled={!ready || !!pending}
                      onClick={() => void act('chatgpt', { returnTo })}
                    >
                      {pending === 'chatgpt'
                        ? 'Opening ChatGPT…'
                        : 'Continue with ChatGPT'}
                    </Button>
                  )}
                </div>
                <div className="auth-divider">or use an email link</div>
              </>
            )}
            {message ? (
              <output className="auth-sent">
                <h2>Check your inbox</h2>
                <p>{message}</p>
                <p>
                  Check spam if it has not arrived. Open the link, then choose
                  Sign me in.
                </p>
                <Button variant="secondary" onClick={() => setMessage('')}>
                  Send another link
                </Button>
              </output>
            ) : (
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  void act('magic-link', { email, returnTo });
                }}
                className="auth-form"
              >
                <label htmlFor="sign-in-email">Owner email</label>
                <Input
                  id="sign-in-email"
                  type="email"
                  autoComplete="email"
                  placeholder="you@example.com"
                  required
                  maxLength={254}
                  value={email}
                  onChange={(event) => setEmail(event.target.value)}
                  disabled={!!pending}
                />
                <Button
                  type="submit"
                  disabled={!options?.magicLink || !!pending}
                >
                  {pending === 'magic-link'
                    ? 'Sending link…'
                    : 'Email me a sign-in link'}
                </Button>
                <p className="helper">
                  No password. The link expires in 1 hour.
                </p>
              </form>
            )}
            {optionsError ? (
              <div className="auth-notice" role="alert">
                <p>
                  Sign-in options could not load. Check your connection and try
                  again.
                </p>
                <Button
                  variant="secondary"
                  onClick={() => setReload((value) => value + 1)}
                >
                  Retry sign-in options
                </Button>
              </div>
            ) : !options ? (
              <output className="helper">Loading sign-in options…</output>
            ) : (
              !options.magicLink && (
                <output className="helper">
                  Email sign-in is unavailable. Use another option above.
                </output>
              )
            )}
          </>
        )}
      </section>
    </main>
  );
}

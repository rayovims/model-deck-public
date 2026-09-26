import * as React from 'react';

const MOBILE_QUERY =
  '(max-width: 800px), (hover: none) and (pointer: coarse) and (max-height: 600px)';

export function useIsMobile() {
  const [isMobile, setIsMobile] = React.useState<boolean | undefined>(
    undefined,
  );

  React.useEffect(() => {
    const mql = window.matchMedia(MOBILE_QUERY);
    const onChange = () => {
      setIsMobile(mql.matches);
    };
    mql.addEventListener('change', onChange);
    setIsMobile(mql.matches);
    return () => mql.removeEventListener('change', onChange);
  }, []);

  return !!isMobile;
}

function subscribe(onChange: () => void) {
  const mql = window.matchMedia(MOBILE_QUERY);
  mql.addEventListener('change', onChange);
  return () => mql.removeEventListener('change', onChange);
}

// Null on the server and during hydration, so the stylesheet's own phone
// query decides the first paint and only one navigation is mounted after it.
export function usePhoneLayout() {
  return React.useSyncExternalStore<boolean | null>(
    subscribe,
    () => window.matchMedia(MOBILE_QUERY).matches,
    () => null,
  );
}

// Whether a layout query matches; null on the server and during hydration so
// the stylesheet's own query decides the first paint.
export function useMediaQuery(query: string) {
  const subscribeToQuery = React.useCallback(
    (onChange: () => void) => {
      const mql = window.matchMedia(query);
      mql.addEventListener('change', onChange);
      return () => mql.removeEventListener('change', onChange);
    },
    [query],
  );
  return React.useSyncExternalStore<boolean | null>(
    subscribeToQuery,
    () => window.matchMedia(query).matches,
    () => null,
  );
}

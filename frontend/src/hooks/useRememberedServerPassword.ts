import { useCallback, useEffect, useMemo, useState } from 'react';

type ServerLoginKind = 'repeater' | 'room';

type StoredPassword = {
  password: string;
};

// Othex: kept name: browsers already store this under it (CONTRIBUTING.md, "Names that stay").
const STORAGE_KEY_PREFIX = 'remoteterm-server-password';

function getStorageKey(kind: ServerLoginKind, publicKey: string): string {
  return `${STORAGE_KEY_PREFIX}:${kind}:${publicKey}`;
}

function loadStoredPassword(kind: ServerLoginKind, publicKey: string): StoredPassword | null {
  try {
    const raw = localStorage.getItem(getStorageKey(kind, publicKey));
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<StoredPassword>;
    if (typeof parsed.password !== 'string' || parsed.password.length === 0) {
      return null;
    }
    return { password: parsed.password };
  } catch {
    return null;
  }
}

export function useRememberedServerPassword(kind: ServerLoginKind, publicKey: string) {
  const storageKey = useMemo(() => getStorageKey(kind, publicKey), [kind, publicKey]);
  const [password, setPassword] = useState('');
  const [rememberPassword, setRememberPassword] = useState(false);

  useEffect(() => {
    const stored = loadStoredPassword(kind, publicKey);
    if (stored) {
      setPassword(stored.password);
      setRememberPassword(true);
      return;
    }

    setPassword('');
    setRememberPassword(false);
  }, [kind, publicKey, storageKey]);

  // Othex: only a login the server confirmed is remembered (and only when
  // Remember is on); otherwise the submitted password leaves the form after use.
  // A failed login keeps it in the field for Retry and stores nothing.
  const persistAfterLogin = useCallback(
    (submittedPassword: string, confirmed = true) => {
      const trimmedPassword = submittedPassword.trim();
      if (!trimmedPassword || !confirmed) {
        return;
      }

      if (!rememberPassword) {
        try {
          localStorage.removeItem(storageKey);
        } catch {
          // localStorage may be unavailable
        }
        setPassword('');
      } else {
        try {
          localStorage.setItem(storageKey, JSON.stringify({ password: trimmedPassword }));
        } catch {
          // localStorage may be unavailable
        }
        setPassword(trimmedPassword);
      }
    },
    [rememberPassword, storageKey]
  );

  return {
    password,
    setPassword,
    rememberPassword,
    setRememberPassword,
    persistAfterLogin,
  };
}

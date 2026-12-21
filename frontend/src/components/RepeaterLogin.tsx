import { useCallback, type FormEvent } from 'react';
import { Input } from './ui/input';
import { Button } from './ui/button';
import { Checkbox } from './ui/checkbox';
import { shouldAutoFocusInput } from '../utils/autoFocusInput';
import { ContactAvatar } from './ContactAvatar';
import { formatTime } from '../utils/messageParser';
import type { Contact } from '../types';
// Othex: one access layout for rooms and repeaters (who, last heard, route, then login)
import { HopChain } from '../othex/HopChain';
import { hopsText, routeChain } from '../othex/radio/repeaterRoute';

const OTHEX_PRIMARY =
  'h-11 w-full rounded-othex bg-[hsl(var(--othex-button))] text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))]';

interface RepeaterLoginProps {
  repeaterName: string;
  loading: boolean;
  error: string | null;
  password: string;
  onPasswordChange: (password: string) => void;
  rememberPassword: boolean;
  onRememberPasswordChange: (checked: boolean) => void;
  onLogin: (password: string) => Promise<void>;
  onLoginAsGuest: () => Promise<void>;
  description?: string;
  passwordPlaceholder?: string;
  loginLabel?: string;
  guestLabel?: string;
  /** Othex: the room or repeater, for last heard and the stored route. */
  contact?: Contact | null;
  /** Othex: known contacts, to name the hops of the route. */
  contacts?: Contact[];
  /** Othex: this radio's name, the start of the route. */
  radioName?: string | null;
}

export function RepeaterLogin({
  repeaterName,
  loading,
  error,
  password,
  onPasswordChange,
  rememberPassword,
  onRememberPasswordChange,
  onLogin,
  onLoginAsGuest,
  description = 'Log in to access repeater dashboard',
  passwordPlaceholder = 'Repeater password...',
  loginLabel = 'Login with Password',
  guestLabel = 'Login as Guest / ACLs',
  contact = null,
  contacts = [],
  radioName = null,
}: RepeaterLoginProps) {
  const handleSubmit = useCallback(
    async (e: FormEvent) => {
      e.preventDefault();
      if (loading) return;
      await onLogin(password.trim());
    },
    [password, loading, onLogin]
  );

  const route = contact
    ? { path: contact.direct_path, path_len: contact.direct_path_len ?? -1 }
    : null;
  const hasRoute = !!route && route.path_len >= 0;
  return (
    <div className="flex-1 flex items-start justify-center p-4 md:items-center">
      <div className="w-full max-w-md space-y-5">
        <section
          className="space-y-3 rounded-othex bg-surface-1 p-4"
          aria-label={`About ${repeaterName}`}
          data-testid="access-summary"
        >
          <div className="flex items-center gap-3">
            {contact && (
              <ContactAvatar
                name={contact.name}
                publicKey={contact.public_key}
                size={44}
                contactType={contact.type}
              />
            )}
            <div className="min-w-0">
              <h2 className="truncate text-lg font-medium">{repeaterName}</h2>
              <p className="text-sm text-muted-foreground">{description}</p>
            </div>
          </div>
          {contact && (
            <>
              <p className="text-sm text-muted-foreground">
                {contact.last_seen
                  ? `Last heard ${formatTime(contact.last_seen)}`
                  : 'Not heard yet'}
                {' · '}
                {hasRoute ? `Route: ${hopsText(route.path_len)}` : 'No stored route: flood'}
              </p>
              {hasRoute && (
                <HopChain
                  nodes={routeChain(
                    route,
                    { name: radioName || 'This radio', publicKey: null },
                    { name: repeaterName, publicKey: contact.public_key },
                    contacts
                  )}
                  label={`Route to ${repeaterName}`}
                />
              )}
            </>
          )}
        </section>

        <form onSubmit={handleSubmit} className="space-y-4 px-1" autoComplete="off">
          <Input
            type="password"
            autoComplete="off"
            name="repeater-password"
            data-lpignore="true"
            data-1p-ignore="true"
            data-bwignore="true"
            value={password}
            onChange={(e) => onPasswordChange(e.target.value)}
            placeholder={passwordPlaceholder}
            aria-label="Repeater password"
            disabled={loading}
            autoFocus={shouldAutoFocusInput()}
            className="h-11"
          />

          <label
            htmlFor="remember-server-password"
            className="flex min-h-[44px] items-center gap-2 text-sm text-muted-foreground"
          >
            <Checkbox
              id="remember-server-password"
              checked={rememberPassword}
              disabled={loading}
              onCheckedChange={(checked) => onRememberPasswordChange(checked === true)}
            />
            <span>Remember password</span>
          </label>

          {rememberPassword && (
            <p className="text-[0.8125rem] text-muted-foreground">
              Passwords are stored unencrypted in local browser storage for this domain. It is
              highly recommended to login via ACLs after your first successful login; saving the
              password is not recommended.
            </p>
          )}

          {error && (
            <p className="text-sm text-destructive" role="alert">
              {error}
            </p>
          )}

          <div className="flex flex-col gap-2">
            <Button type="submit" disabled={loading} className={OTHEX_PRIMARY}>
              {loading ? 'Logging in...' : loginLabel}
            </Button>
            <Button
              type="button"
              variant="ghost"
              disabled={loading}
              className="h-11 w-full rounded-othex text-[hsl(var(--accent-teal))] hover:bg-surface-2"
              onClick={onLoginAsGuest}
            >
              {guestLabel}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}

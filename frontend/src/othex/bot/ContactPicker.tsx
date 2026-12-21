import { useId, useMemo, useState, type KeyboardEvent } from 'react';
import { X } from 'lucide-react';

import { cn } from '@/lib/utils';

import type { MeshContact } from './api';

export const FULL_KEY = 64;
export const MIN_PREFIX = 12;
const MAX_SUGGESTIONS = 6;

export interface ContactPickerProps {
  /** Accessible name of the search box, e.g. "Add an allowed sender". */
  label: string;
  /** Public keys or key starts (lower-case hex). */
  values: readonly string[];
  onChange: (values: string[]) => void;
  contacts: readonly MeshContact[];
  /** Admins: only a full 64-character key is accepted. */
  fullKeyOnly?: boolean;
  placeholder?: string;
  emptyText?: string;
  disabled?: boolean;
  className?: string;
}

/** Contact whose key is `value` or starts with it. */
export function contactFor(
  value: string,
  contacts: readonly MeshContact[]
): MeshContact | undefined {
  const v = value.toLowerCase();
  return contacts.find((c) => c.public_key.toLowerCase().startsWith(v));
}

/** Plain-words problem with a typed key, or null when it can be added. */
export function rawKeyProblem(raw: string, fullKeyOnly = false): string | null {
  const v = raw.trim().toLowerCase();
  if (!/^[0-9a-f]+$/.test(v)) {
    return fullKeyOnly
      ? 'Pick a contact, or paste their full 64-character public key.'
      : `Pick a contact, or type at least ${MIN_PREFIX} characters of a public key.`;
  }
  if (fullKeyOnly && v.length !== FULL_KEY) {
    return 'Admins need the full 64-character public key.';
  }
  if (!fullKeyOnly && (v.length < MIN_PREFIX || v.length > FULL_KEY)) {
    return `A key start needs ${MIN_PREFIX} to ${FULL_KEY} characters.`;
  }
  return null;
}

/** Contacts matching `query` by name (any part) or key start, newest first. */
export function searchContacts(
  query: string,
  contacts: readonly MeshContact[],
  exclude: readonly string[] = []
): MeshContact[] {
  const q = query.trim().toLowerCase();
  if (!q) return [];
  const taken = exclude.map((v) => v.toLowerCase());
  return contacts
    .filter((c) => {
      const key = c.public_key.toLowerCase();
      if (taken.some((t) => key.startsWith(t))) return false;
      return (c.name ?? '').toLowerCase().includes(q) || key.startsWith(q);
    })
    .sort((a, b) => (b.last_seen ?? 0) - (a.last_seen ?? 0))
    .slice(0, MAX_SUGGESTIONS);
}

function short(key: string): string {
  return key.slice(0, 8).toLowerCase();
}

/**
 * Othex bot: pick people from your contacts (search by name, see the short
 * key), or type a key by hand. Chips with remove; duplicates refused.
 */
export function ContactPicker({
  label,
  values,
  onChange,
  contacts,
  fullKeyOnly = false,
  placeholder = 'Search by name or key',
  emptyText = 'Nobody added yet.',
  disabled,
  className,
}: ContactPickerProps) {
  const [query, setQuery] = useState('');
  const [active, setActive] = useState(0);
  const [problem, setProblem] = useState<string | null>(null);
  const listId = useId();

  const matches = useMemo(() => searchContacts(query, contacts, values), [query, contacts, values]);
  const open = matches.length > 0 && !disabled;

  const addKey = (key: string) => {
    const v = key.trim().toLowerCase();
    if (values.some((x) => x.toLowerCase() === v)) {
      setProblem('Already in the list.');
      return;
    }
    setProblem(null);
    setQuery('');
    setActive(0);
    onChange([...values, v]);
  };

  const addRaw = () => {
    const v = query.trim();
    if (!v) return;
    const issue = rawKeyProblem(v, fullKeyOnly);
    if (issue) {
      setProblem(issue);
      return;
    }
    addKey(v);
  };

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown' && open) {
      e.preventDefault();
      setActive((a) => Math.min(matches.length - 1, a + 1));
    } else if (e.key === 'ArrowUp' && open) {
      e.preventDefault();
      setActive((a) => Math.max(0, a - 1));
    } else if (e.key === 'Escape') {
      setQuery('');
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (open && matches[active]) addKey(matches[active].public_key);
      else addRaw();
    }
  };

  return (
    <div className={cn('flex flex-col gap-2', className)}>
      {values.length === 0 ? (
        <p className="text-xs text-muted-foreground">{emptyText}</p>
      ) : (
        <ul className="flex flex-wrap gap-2" aria-label={`${label}: list`}>
          {values.map((v) => {
            const c = contactFor(v, contacts);
            const name = c?.name?.trim() || 'Unknown node';
            return (
              <li
                key={v}
                data-testid="picker-chip"
                className="inline-flex min-h-[44px] max-w-full items-center gap-1 rounded-[10px] bg-muted pl-3 text-sm text-foreground"
              >
                <span className="truncate">{name}</span>
                <span className="shrink-0 font-mono text-xs text-muted-foreground">
                  {short(v)}
                  {v.length < FULL_KEY ? '…' : ''}
                </span>
                <button
                  type="button"
                  disabled={disabled}
                  aria-label={`Remove ${name} ${short(v)}`}
                  onClick={() => onChange(values.filter((x) => x !== v))}
                  className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-[10px] text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
                >
                  <X className="h-4 w-4" aria-hidden="true" />
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <div className="relative flex gap-2">
        <input
          type="text"
          role="combobox"
          aria-label={label}
          aria-expanded={open}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={open ? `${listId}-${active}` : undefined}
          aria-invalid={problem ? true : undefined}
          value={query}
          disabled={disabled}
          placeholder={placeholder}
          autoComplete="off"
          spellCheck={false}
          onChange={(e) => {
            setQuery(e.target.value);
            setActive(0);
            if (problem) setProblem(null);
          }}
          onKeyDown={onKeyDown}
          className="min-h-[44px] min-w-0 flex-1 rounded-[10px] border border-transparent bg-card px-3 text-base text-foreground placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50 md:text-sm"
        />
        <button
          type="button"
          disabled={disabled || !query.trim()}
          onClick={() => (open && matches[active] ? addKey(matches[active].public_key) : addRaw())}
          className="min-h-[44px] shrink-0 rounded-[10px] bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50"
        >
          Add
        </button>
      </div>
      {open ? (
        <ul
          id={listId}
          role="listbox"
          aria-label={`${label}: matching contacts`}
          className="flex flex-col gap-1 rounded-[10px] bg-card p-1"
        >
          {matches.map((c, i) => (
            <li
              key={c.public_key}
              id={`${listId}-${i}`}
              role="option"
              aria-selected={i === active}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => addKey(c.public_key)}
              className={cn(
                'flex min-h-[44px] cursor-pointer items-center gap-3 rounded-[10px] px-3 text-sm text-foreground',
                i === active ? 'bg-muted' : 'hover:bg-muted/60'
              )}
            >
              <span className="min-w-0 flex-1 truncate">{c.name?.trim() || 'Unknown node'}</span>
              <span className="shrink-0 font-mono text-xs text-muted-foreground">
                {short(c.public_key)}
              </span>
            </li>
          ))}
        </ul>
      ) : null}
      {problem ? (
        <p role="alert" className="text-xs text-muted-foreground">
          {problem}
        </p>
      ) : null}
    </div>
  );
}

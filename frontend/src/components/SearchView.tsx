import { useState, useEffect, useLayoutEffect, useMemo, useRef, useCallback } from 'react';
import { Hash, SearchX } from 'lucide-react';
import { api, isAbortError } from '../api';
import type { Contact, Channel } from '../types';
import { CONTACT_TYPE_REPEATER } from '../types';
import { formatTime } from '../utils/messageParser';
import { Input } from './ui/input';
import { ContactAvatar } from './ContactAvatar';
import { useOthexVisibleMessages } from '../othex/deletedMessages'; // Othex: deleted messages
// Othex: day groups, In/From filters, stable pages, error + Retry, return to results.
import {
  buildSearchQuery,
  groupByDay,
  lastSearch,
  mergePage,
  nextCursor,
  saveSearch,
  searchScope,
  setSearchReturn,
  type SearchHit,
} from '../othex/chat/search';
import { EmptyState } from '../othex/ui';

const SEARCH_PAGE_SIZE = 50;
const DEBOUNCE_MS = 300;

type SearchResult = SearchHit;

const FILTER_SELECT =
  'h-11 min-w-0 flex-1 rounded-othex border-0 bg-surface-2 px-3 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';
const FILLED_BUTTON =
  'h-11 rounded-othex bg-[hsl(var(--othex-button))] px-4 text-sm text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

const SEARCH_OPERATOR_RE = /(?<!\S)(user|channel):(?:"((?:[^"\\]|\\.)*)"|(\S+))/gi;

export interface SearchNavigateTarget {
  id: number;
  type: 'PRIV' | 'CHAN';
  conversation_key: string;
  conversation_name: string;
}

export interface SearchViewProps {
  contacts: Contact[];
  channels: Channel[];
  visibilityVersion?: number;
  onNavigateToMessage: (target: SearchNavigateTarget) => void;
  prefillRequest?: {
    query: string;
    nonce: number;
  } | null;
}

function highlightMatch(text: string, query: string): React.ReactNode[] {
  if (!query) return [text];
  const parts: React.ReactNode[] = [];
  const regex = new RegExp(`(${query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi');
  const segments = text.split(regex);
  for (let i = 0; i < segments.length; i++) {
    if (regex.test(segments[i])) {
      parts.push(
        <mark key={i} className="rounded-sm bg-[hsl(var(--othex-button))] px-0.5 text-foreground">
          {segments[i]}
        </mark>
      );
    } else {
      parts.push(segments[i]);
    }
    // Reset lastIndex since we're using test() in a loop
    regex.lastIndex = 0;
  }
  return parts;
}

/**
 * Othex 1.2.0: for a long message whose first match would sit past the two
 * visible lines, show an excerpt centered on that match, with ellipses where
 * text is left out. Short messages and early matches stay as they are.
 */
export function excerptAroundMatch(text: string, query: string, budget = 100): string {
  const q = query.trim().toLowerCase();
  if (!q || text.length <= budget) return text;
  const lower = text.toLowerCase();
  let idx = lower.indexOf(q);
  let len = q.length;
  if (idx < 0) {
    const first = q.split(/\s+/)[0];
    idx = first ? lower.indexOf(first) : -1;
    len = first?.length ?? 0;
  }
  if (idx < 0 || idx + len <= budget * 0.6) return text;
  let start = Math.max(0, idx - Math.floor((budget - len) / 2));
  let end = Math.min(text.length, start + Math.max(budget, len));
  start = Math.max(0, Math.min(start, end - budget));
  // Prefer whole words at the cut points, without losing the match.
  if (start > 0) {
    const space = text.indexOf(' ', start);
    if (space > -1 && space < idx && space - start < 15) start = space + 1;
  }
  if (end < text.length) {
    const space = text.lastIndexOf(' ', end);
    if (space > idx + len && end - space < 15) end = space;
  }
  return `${start > 0 ? '…' : ''}${text.slice(start, end).trim()}${end < text.length ? '…' : ''}`;
}

function getHighlightQuery(query: string): string {
  const fragments: string[] = [];
  let lastIndex = 0;
  let foundOperator = false;

  for (const match of query.matchAll(SEARCH_OPERATOR_RE)) {
    foundOperator = true;
    fragments.push(query.slice(lastIndex, match.index));
    lastIndex = (match.index ?? 0) + match[0].length;
  }

  if (!foundOperator) {
    return query;
  }

  fragments.push(query.slice(lastIndex));
  return fragments
    .map((fragment) => fragment.trim())
    .filter(Boolean)
    .join(' ');
}

export function SearchView({
  contacts,
  channels,
  visibilityVersion = 0,
  onNavigateToMessage,
  prefillRequest = null,
}: SearchViewProps) {
  // Othex: come back to the last search unless a new one was asked for.
  const [restored] = useState(() => (prefillRequest ? null : lastSearch()));
  const [query, setQuery] = useState(restored?.query ?? '');
  const [debouncedQuery, setDebouncedQuery] = useState(restored?.query.trim() ?? '');
  const [scope, setScope] = useState(restored?.scope ?? '');
  const [from, setFrom] = useState(restored?.from ?? '');
  const [allResults, setResults] = useState<SearchResult[]>(restored?.results ?? []);
  const results = useOthexVisibleMessages(allResults); // Othex: deleted on any device
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [hasMore, setHasMore] = useState(restored?.hasMore ?? false);
  const [attempt, setAttempt] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const skipFetchRef = useRef(restored !== null && restored.results.length > 0);
  const highlightQuery = getHighlightQuery(debouncedQuery);
  const apiQuery = buildSearchQuery(debouncedQuery, from);

  // Debounce query
  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedQuery(query.trim());
    }, DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    if (!prefillRequest) {
      return;
    }

    const nextQuery = prefillRequest.query.trim();
    setQuery(nextQuery);
    setDebouncedQuery(nextQuery);
    setScope('');
    setFrom('');
    inputRef.current?.focus();
  }, [prefillRequest]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  // Fetch the first page whenever the search changes
  useEffect(() => {
    if (skipFetchRef.current) {
      skipFetchRef.current = false;
      return;
    }
    setResults([]);
    setHasMore(false);
    setFailed(false);
    if (!apiQuery) {
      abortRef.current?.abort();
      setLoading(false);
      return;
    }

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    api
      .getMessages(
        { q: apiQuery, limit: SEARCH_PAGE_SIZE, offset: 0, ...searchScope(scope) },
        controller.signal
      )
      .then((data) => {
        setResults(data as SearchResult[]);
        setHasMore(data.length >= SEARCH_PAGE_SIZE);
      })
      .catch((err) => {
        if (!isAbortError(err)) {
          console.error('Search failed:', err);
          setFailed(true);
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => controller.abort();
  }, [apiQuery, scope, visibilityVersion, attempt]);

  // Next page by cursor (the oldest hit so far), so new messages never shift it.
  const loadMore = useCallback(() => {
    const cursor = nextCursor(allResults);
    if (!apiQuery || loading || !cursor) return;

    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    setLoading(true);
    setFailed(false);
    api
      .getMessages(
        { q: apiQuery, limit: SEARCH_PAGE_SIZE, ...cursor, ...searchScope(scope) },
        controller.signal
      )
      .then((data) => {
        setResults((prev) => mergePage(prev, data as SearchResult[]));
        setHasMore(data.length >= SEARCH_PAGE_SIZE);
      })
      .catch((err) => {
        if (!isAbortError(err)) {
          console.error('Search load more failed:', err);
          setFailed(true);
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
  }, [apiQuery, scope, loading, allResults]);

  const retry = useCallback(() => {
    if (allResults.length > 0) loadMore();
    else setAttempt((n) => n + 1);
  }, [allResults.length, loadMore]);

  // Resolve conversation name from contacts/channels
  const getConversationName = useCallback(
    (result: SearchResult): string => {
      if (result.type === 'CHAN') {
        const channel = channels.find(
          (c) => c.key.toUpperCase() === result.conversation_key.toUpperCase()
        );
        return channel?.name || result.conversation_key.slice(0, 8);
      }
      const contact = contacts.find(
        (c) => c.public_key.toLowerCase() === result.conversation_key.toLowerCase()
      );
      return contact?.name || result.conversation_key.slice(0, 12);
    },
    [contacts, channels]
  );

  const remember = useCallback(() => {
    saveSearch({
      query,
      scope,
      from,
      results: allResults,
      hasMore,
      scrollTop: listRef.current?.scrollTop ?? 0,
    });
  }, [query, scope, from, allResults, hasMore]);

  const handleResultClick = useCallback(
    (result: SearchResult) => {
      remember();
      setSearchReturn(
        `${result.type === 'CHAN' ? 'channel' : 'contact'}:${result.conversation_key.toLowerCase()}`
      );
      onNavigateToMessage({
        id: result.id,
        type: result.type,
        conversation_key: result.conversation_key,
        conversation_name: getConversationName(result),
      });
    },
    [onNavigateToMessage, getConversationName, remember]
  );

  // Focus input on mount, or put the list back where it was
  useLayoutEffect(() => {
    if (restored && restored.results.length > 0 && listRef.current) {
      listRef.current.scrollTop = restored.scrollTop;
      return;
    }
    inputRef.current?.focus();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- mount only
  }, []);

  const contactByKey = useMemo(() => {
    const map = new Map<string, Contact>();
    for (const c of contacts) map.set(c.public_key.toLowerCase(), c);
    return map;
  }, [contacts]);
  const scopeOptions = useMemo(() => {
    const chans = [...channels]
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((c) => ({ value: `channel:${c.key}`, label: c.name }));
    const people = contacts
      .filter((c) => c.name && c.type !== CONTACT_TYPE_REPEATER)
      .sort((a, b) => (a.name ?? '').localeCompare(b.name ?? ''))
      .map((c) => ({ value: `contact:${c.public_key}`, label: c.name ?? '' }));
    return { chans, people };
  }, [channels, contacts]);
  const senderOptions = useMemo(
    () =>
      [
        ...new Set(
          contacts
            .filter((c) => c.name && c.type !== CONTACT_TYPE_REPEATER)
            .map((c) => c.name as string)
        ),
      ].sort((a, b) => a.localeCompare(b)),
    [contacts]
  );
  const groups = useMemo(() => groupByDay(results), [results]);
  const searching = !!apiQuery;

  return (
    <div className="flex h-full flex-col">
      <h2 className="px-4 pb-1 pt-3 text-base font-medium">Message Search</h2>

      <div className="flex flex-col gap-2 px-4 pb-3 pt-1">
        <Input
          ref={inputRef}
          type="search"
          placeholder="Search all messages"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="h-11 rounded-othex border-0 bg-surface-2 text-base md:text-sm"
          aria-label="Search messages"
        />
        <div className="flex gap-2">
          <select
            className={FILTER_SELECT}
            value={scope}
            onChange={(e) => setScope(e.target.value)}
            aria-label="Search in"
          >
            <option value="">In: all chats</option>
            {scopeOptions.chans.length > 0 && (
              <optgroup label="Channels">
                {scopeOptions.chans.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </optgroup>
            )}
            {scopeOptions.people.length > 0 && (
              <optgroup label="Direct">
                {scopeOptions.people.map((o) => (
                  <option key={o.value} value={o.value}>
                    {o.label}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
          <select
            className={FILTER_SELECT}
            value={from}
            onChange={(e) => setFrom(e.target.value)}
            aria-label="Search from"
          >
            <option value="">From: anyone</option>
            {senderOptions.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </div>
      </div>

      {/* Results */}
      <div className="flex-1 overflow-y-auto pb-4" ref={listRef}>
        {!searching && (
          <div className="px-6 py-6 text-sm text-muted-foreground">
            <p className="text-foreground/90">Type to search across all messages</p>
            <p className="mt-2 text-[0.8125rem]">
              Tip: use <code>user:</code> or <code>channel:</code> for keys or names, and wrap names
              with spaces in them in quotes. The filters above do the same.
            </p>
            <p className="mt-2 text-[0.8125rem] text-faint">
              Senders in channels are matched by the name they advertised, so two people with the
              same name show together. This matching is best effort.
            </p>
          </div>
        )}

        {searching && failed && (
          <div
            className="mx-4 flex items-center gap-3 rounded-othex bg-surface-1 px-4 py-3 text-sm text-muted-foreground"
            role="alert"
          >
            <span className="flex-1">
              Search did not finish. Check the connection and try again.
            </span>
            <button type="button" onClick={retry} className={FILLED_BUTTON}>
              Retry
            </button>
          </div>
        )}

        {searching && !failed && results.length === 0 && !loading && (
          <EmptyState
            icon={<SearchX className="h-6 w-6" />}
            text={`No messages found for “${apiQuery}”`}
          />
        )}

        {groups.map((group) => (
          <section key={group.label} aria-label={group.label} className="pt-2">
            <h3 className="px-4 pb-1 text-[0.8125rem] font-normal text-faint">{group.label}</h3>
            {group.items.map((result) => {
              const convName = getConversationName(result);
              const contact =
                result.type === 'PRIV'
                  ? contactByKey.get(result.conversation_key.toLowerCase())
                  : undefined;
              const body =
                result.sender_name && result.text.startsWith(`${result.sender_name}: `)
                  ? result.text.slice(result.sender_name.length + 2)
                  : result.text;

              return (
                <div
                  key={result.id}
                  data-testid="search-result"
                  className="mx-1.5 flex min-h-[56px] cursor-pointer items-start gap-3 rounded-othex px-2.5 py-2 transition-colors hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  role="button"
                  tabIndex={0}
                  onClick={() => handleResultClick(result)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      handleResultClick(result);
                    }
                  }}
                >
                  {result.type === 'PRIV' ? (
                    <ContactAvatar
                      name={contact?.name ?? convName}
                      publicKey={result.conversation_key}
                      size={36}
                      contactType={contact?.type}
                    />
                  ) : (
                    <span
                      aria-hidden="true"
                      className="flex h-9 w-9 flex-shrink-0 items-center justify-center rounded-full bg-surface-2 text-muted-foreground"
                    >
                      <Hash className="h-4 w-4" />
                    </span>
                  )}
                  <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span className="flex items-baseline gap-2">
                      <span className="min-w-0 flex-1 truncate text-[0.9375rem] text-foreground/90">
                        {convName}
                      </span>
                      <span className="flex-shrink-0 text-[0.8125rem] text-faint">
                        {formatTime(result.received_at)}
                      </span>
                    </span>
                    <span className="line-clamp-2 break-words text-sm text-muted-foreground">
                      {result.sender_name && !result.outgoing && (
                        <span className="text-foreground/70">{result.sender_name}: </span>
                      )}
                      {result.outgoing && <span className="text-foreground/70">You: </span>}
                      {highlightMatch(excerptAroundMatch(body, highlightQuery), highlightQuery)}
                    </span>
                  </span>
                </div>
              );
            })}
          </section>
        ))}

        {loading && (
          <div className="p-4 text-center text-sm text-muted-foreground" role="status">
            Searching…
          </div>
        )}

        {hasMore && !loading && !failed && (
          <div className="p-4 text-center">
            <button
              type="button"
              onClick={loadMore}
              className="h-11 rounded-othex bg-surface-2 px-4 text-sm text-foreground hover:bg-surface-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              Load more results
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

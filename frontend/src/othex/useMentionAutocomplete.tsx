// Othex: "@" screen-name list for the composer.
//
// Works from the input event and selectionStart, so it also runs on phone
// keyboards that send no usable keydown for letters (Chrome on Android reports
// keyCode 229). Keyboard: up/down move, Enter or Tab pick, Esc closes. Touch:
// tap a name. While the list is closed the only Enter this takes is one that
// confirms an input-method word (isComposing), which must never send.

import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type RefObject,
} from 'react';

import { ContactAvatar } from '../components/ContactAvatar';
import { cn } from '@/lib/utils';
import {
  applyMentionPick,
  findMentionQuery,
  rankMentionCandidates,
  type MentionMeta,
  type MentionQuery,
  type TextWithCaret,
} from './mentions';
import { timeAgo } from './format';

/** Input types a keyboard's Enter arrives as (older keyboards send plain text). */
const LINE_BREAK_INPUT_TYPES = new Set(['insertLineBreak', 'insertParagraph', 'insertText']);

interface Options {
  /** Names to offer, best first. Empty or undefined turns the list off. */
  names: readonly string[] | undefined;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  /** The composer text as React knows it. */
  text: string;
  /** Set the composer text and put the caret at `caret`. */
  commit: (next: TextWithCaret) => void;
  /** Avatar key and last heard per name, for the rows. */
  details?: ReadonlyMap<string, MentionMeta>;
}

export function useMentionAutocomplete({ names, textareaRef, text, commit, details }: Options) {
  const [query, setQuery] = useState<MentionQuery | null>(null);
  // The highlighted name, kept by name so new senders arriving cannot move it.
  const [activeName, setActiveName] = useState<string | null>(null);
  const dismissedAt = useRef<number | null>(null);
  // Shift+Enter with the list open is a newline, not a pick (see takeLineBreak).
  const newlineWanted = useRef(false);
  const listId = useId();

  const matches = useMemo(
    () => (query && names && names.length > 0 ? rankMentionCandidates(names, query.query) : []),
    [names, query]
  );
  const open = matches.length > 0;
  const active = Math.max(0, activeName === null ? 0 : matches.indexOf(activeName));

  useEffect(() => {
    setActiveName(null);
  }, [query?.start, query?.query]);

  const close = useCallback(() => setQuery(null), []);

  /** Re-read the partial mention at the caret (after input, caret moves). */
  const update = useCallback(
    (value: string, caret: number | null, selectionEnd: number | null = caret) => {
      if (!names || names.length === 0 || caret === null) {
        setQuery(null);
        return;
      }
      const found = findMentionQuery(value, caret, selectionEnd ?? caret);
      if (!found) dismissedAt.current = null;
      const next = found && dismissedAt.current === found.start ? null : found;
      setQuery((prev) =>
        prev &&
        next &&
        prev.start === next.start &&
        prev.end === next.end &&
        prev.query === next.query
          ? prev
          : next
      );
    },
    [names]
  );

  const pick = useCallback(
    (name: string | undefined, base: string = text, at: MentionQuery | null = null) => {
      const el = textareaRef.current;
      if (!at) {
        // Re-read the caret when the field still holds `base`; a selection is not a query.
        at =
          el && el.value === base
            ? findMentionQuery(base, el.selectionStart, el.selectionEnd)
            : query;
      }
      if (!name || !at) {
        setQuery(null);
        return;
      }
      dismissedAt.current = null;
      setQuery(null);
      commit(applyMentionPick(base, at, name));
      el?.focus();
    },
    [commit, query, text, textareaRef]
  );

  /**
   * Keydown while the list is open. Returns true when the key was used here,
   * so the composer must not treat it as Enter-to-send.
   */
  const onKeyDown = useCallback(
    (e: KeyboardEvent<HTMLTextAreaElement>): boolean => {
      // Enter that confirms an input-method word is never a send or a pick.
      if (e.key === 'Enter' && e.nativeEvent.isComposing) return true;
      if (!open) return false;
      const composing = e.nativeEvent.isComposing || e.keyCode === 229;
      if (e.key === 'Enter') {
        if (e.shiftKey) {
          newlineWanted.current = true;
          dismissedAt.current = query?.start ?? null;
          setQuery(null);
          return true; // newline goes in; never a send
        }
        // A phone keyboard mid-word: let the word commit; the line break it may
        // insert is turned into a pick by takeLineBreak.
        if (composing) return true;
        e.preventDefault();
        pick(matches[active]);
        return true;
      }
      if (composing) return false;
      switch (e.key) {
        case 'ArrowDown':
          e.preventDefault();
          setActiveName(matches[(active + 1) % matches.length]);
          return true;
        case 'ArrowUp':
          e.preventDefault();
          setActiveName(matches[(active - 1 + matches.length) % matches.length]);
          return true;
        case 'Tab':
          // Shift+Tab (and Ctrl/Alt/Meta+Tab) keep moving focus as usual.
          if (e.shiftKey || e.ctrlKey || e.altKey || e.metaKey) return false;
          e.preventDefault();
          pick(matches[active]);
          return true;
        case 'Escape':
          e.preventDefault();
          e.stopPropagation(); // close the list only, not a panel around the composer
          dismissedAt.current = query?.start ?? null;
          setQuery(null);
          return true;
        default:
          return false;
      }
    },
    [open, matches, active, pick, query]
  );

  /**
   * Phone keyboards can send Enter as plain input (a "\n" with no usable
   * keydown). With the list open, that line break picks the name instead.
   * Only a typed line break counts: never a paste, a drop or an input-method
   * word. Returns true when the input was used here.
   */
  const takeLineBreak = useCallback(
    (value: string, caret: number | null, inputType?: string): boolean => {
      if (newlineWanted.current) {
        newlineWanted.current = false;
        return false;
      }
      if (inputType && !LINE_BREAK_INPUT_TYPES.has(inputType)) return false;
      if (!open || !query || caret === null || caret < 1) return false;
      if (value[caret - 1] !== '\n') return false;
      const base = value.slice(0, caret - 1) + value.slice(caret);
      if (base !== text) return false;
      const at = findMentionQuery(base, caret - 1);
      if (!at || at.start !== query.start) return false;
      pick(matches[active], base, at);
      return true;
    },
    [open, query, text, matches, active, pick]
  );

  const optionId = (i: number) => `${listId}-opt-${i}`;

  const textareaProps = {
    'aria-autocomplete': 'list' as const,
    'aria-controls': open ? listId : undefined,
    'aria-activedescendant': open ? optionId(active) : undefined,
  };

  const picker = open ? (
    <MentionList
      id={listId}
      names={matches}
      details={details}
      active={active}
      optionId={optionId}
      onHover={(i) => setActiveName(matches[i] ?? null)}
      onPick={(name) => pick(name)}
    />
  ) : null;

  return { open, matches, active, update, close, onKeyDown, takeLineBreak, picker, textareaProps };
}

function MentionList({
  id,
  names,
  details,
  active,
  optionId,
  onHover,
  onPick,
}: {
  id: string;
  names: string[];
  details?: ReadonlyMap<string, MentionMeta>;
  active: number;
  optionId: (i: number) => string;
  onHover: (i: number) => void;
  onPick: (name: string) => void;
}) {
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = listRef.current?.querySelector<HTMLElement>(`[data-index="${active}"]`);
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [active]);

  return (
    <div
      ref={listRef}
      id={id}
      role="listbox"
      aria-label="Screen names"
      data-othex-mentions=""
      // Keep the keyboard up: a tap here must not take focus from the composer.
      onMouseDown={(e) => e.preventDefault()}
      onPointerDown={(e) => e.preventDefault()}
      className="absolute bottom-full left-0 right-0 z-30 mb-2 max-h-[min(22rem,42vh)] overflow-y-auto rounded-md bg-popover py-1 text-popover-foreground shadow-lg"
    >
      {names.map((name, i) => (
        <div
          key={name}
          id={optionId(i)}
          data-index={i}
          role="option"
          aria-label={name}
          aria-selected={i === active}
          onMouseEnter={() => onHover(i)}
          onClick={() => onPick(name)}
          className={cn(
            'flex min-h-[52px] cursor-pointer select-none items-center gap-3 px-3 py-1.5 text-base font-normal md:text-sm',
            i === active ? 'bg-accent text-accent-foreground' : 'text-foreground'
          )}
        >
          <ContactAvatar
            name={name}
            publicKey={details?.get(name)?.publicKey ?? `name:${name}`}
            size={28}
          />
          <span className="flex min-w-0 flex-col">
            <span className="truncate">{name}</span>
            {details && (
              <span className="truncate text-[0.8125rem] text-muted-foreground">
                {details.get(name)?.lastHeard
                  ? `heard ${timeAgo(details.get(name)!.lastHeard)}`
                  : 'not heard here yet'}
              </span>
            )}
          </span>
        </div>
      ))}
    </div>
  );
}

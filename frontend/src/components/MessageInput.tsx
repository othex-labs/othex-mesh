import {
  useState,
  useCallback,
  useImperativeHandle,
  forwardRef,
  useRef,
  useEffect,
  useMemo,
  useLayoutEffect,
  type ChangeEvent,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { Button } from './ui/button';
import { toast } from './ui/sonner';
import { cn } from '@/lib/utils';
import {
  getTextReplaceEnabled,
  getTextReplaceMapJson,
  applyTextReplacements,
} from '../utils/textReplace';
import {
  applyReplyMention,
  replaceOutsideMentions,
  type MentionMeta,
  type TextWithCaret,
} from '../othex/mentions'; // Othex: replies
import { useMentionAutocomplete } from '../othex/useMentionAutocomplete'; // Othex: @ names
import { useMeshpicComposer } from '../othex/meshpic/useMeshpicComposer'; // Othex: images
import { mentionToken } from '../othex/mentions'; // Othex
import {
  beginSend,
  draftForComposer,
  getDraftImage,
  onDraftRestored,
  replyExcerpt,
  saveDraft,
  setDraftImage,
  settleSend,
  type DraftReply,
} from '../othex/chat/drafts'; // Othex: one draft per conversation
import { recordSentQuote } from '../othex/chat/quotes'; // Othex: quoted replies
import type { Message } from '../types';

// MeshCore message size limits (empirically determined from LoRa packet constraints)
// Direct delivery allows ~156 bytes; multi-hop requires buffer for path growth.
// Channels include "sender: " prefix in the encrypted payload.
// All limits are in bytes (UTF-8), not characters, since LoRa packets are byte-constrained.
const DM_HARD_LIMIT = 156; // Max bytes for direct delivery
const DM_WARNING_THRESHOLD = 140; // Conservative for multi-hop
const CHANNEL_HARD_LIMIT = 156; // Base byte limit before sender overhead
const CHANNEL_WARNING_THRESHOLD = 120; // Conservative for multi-hop
const CHANNEL_DANGER_BUFFER = 8; // Red zone starts this many bytes before hard limit

const textEncoder = new TextEncoder();
const RADIO_NO_RESPONSE_SNIPPET = 'no response was heard back';
/** Get UTF-8 byte length of a string (LoRa packets are byte-constrained, not character-constrained). */
function byteLen(s: string): number {
  return textEncoder.encode(s).length;
}

interface MessageInputProps {
  /** Othex: may return the sent message (its id names a quoted reply). */
  onSend: (text: string) => Promise<Message | void>;
  disabled: boolean;
  placeholder?: string;
  /** Conversation type for character limit calculation */
  conversationType?: 'contact' | 'channel' | 'raw';
  /** Sender name (radio name) for channel message limit calculation */
  senderName?: string;
  /** Othex: screen names for the "@" list, best first (channels and rooms). */
  mentionNames?: readonly string[];
  /** Othex: avatar key and last heard per name, for the @ list rows. */
  mentionDetails?: ReadonlyMap<string, MentionMeta>;
  /** Othex: this conversation's draft id (draftKey(), a short hash); text, reply and image persist. */
  draftKey?: string;
  /** Othex: why Send waits (text stays editable); null when it can send. */
  sendBlockedReason?: string | null;
  /** Othex: line under the composer (sending radio, reason, Switch to Auto). */
  footer?: ReactNode;
}

type LimitState = 'normal' | 'warning' | 'danger' | 'error';

export interface MessageInputHandle {
  appendText: (text: string) => void;
  focus: () => void;
  /** Othex: start a reply ("@[Name] " first, caret at the end); null only focuses. */
  replyTo?: (name: string | null, context?: ReplyContext) => void;
}

/** Othex: the message a reply answers (its id and text, for the quote). */
export interface ReplyContext {
  messageId: number | null;
  text: string;
}

export const MessageInput = forwardRef<MessageInputHandle, MessageInputProps>(function MessageInput(
  {
    onSend,
    disabled,
    placeholder,
    conversationType,
    senderName,
    mentionNames,
    mentionDetails: othexMentionDetails,
    draftKey,
    sendBlockedReason,
    footer,
  },
  ref
) {
  // Othex: start from this conversation's draft (MessageInput is keyed per conversation).
  const [text, setText] = useState(() =>
    draftKey ? (draftForComposer(draftKey)?.text ?? '') : ''
  );
  const [reply, setReply] = useState<DraftReply | null>(() =>
    draftKey ? (draftForComposer(draftKey)?.reply ?? null) : null
  );
  const sendBlocked = !!sendBlockedReason;
  const [sending, setSending] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  // Othex: set text and caret together (replies, "@" picks, text replacement).
  // `next` may be a function of the latest text, so queued edits are never lost.
  const pendingCaretRef = useRef<number | null>(null);
  const [caretTick, setCaretTick] = useState(0);
  const commitText = useCallback((next: TextWithCaret | ((prev: string) => TextWithCaret)) => {
    setText((prev) => {
      const result = typeof next === 'function' ? next(prev) : next;
      pendingCaretRef.current = result.caret;
      return result.text;
    });
    setCaretTick((t) => t + 1);
  }, []);
  useLayoutEffect(() => {
    const el = textareaRef.current;
    const caret = pendingCaretRef.current;
    if (!el || caret === null) return;
    pendingCaretRef.current = null;
    el.setSelectionRange(caret, caret);
  }, [caretTick]);
  const mention = useMentionAutocomplete({
    names: mentionNames,
    details: othexMentionDetails,
    textareaRef,
    text,
    commit: commitText,
  });

  /** Resize textarea to fit content, clamped between 1 row and ~6 rows. */
  const autoResize = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    // Clamp: min 40px (≈1 row), max 160px (≈6 rows)
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, []);

  useImperativeHandle(ref, () => ({
    appendText: (appendedText: string) => {
      setText((prev) => prev + appendedText);
      mention.close(); // Othex: a stale "@" query must not survive the edit
      textareaRef.current?.focus();
    },
    focus: () => {
      textareaRef.current?.focus();
    },
    // Othex: Reply chip / sender name / avatar
    replyTo: (name: string | null, context?: ReplyContext) => {
      const el = textareaRef.current;
      // While a send is out the draft is locked; leave it.
      if (!el || sending || disabled) return;
      mention.close();
      commitText((prev) =>
        name ? applyReplyMention(prev, name, mentionNames) : { text: prev, caret: prev.length }
      );
      if (name && context) {
        setReply({ name, messageId: context.messageId, excerpt: replyExcerpt(context.text) });
      }
      el.focus();
      // On a phone the keyboard opens and shrinks the view; bring the composer back.
      if (window.matchMedia?.('(max-width: 767px)').matches) {
        window.setTimeout(() => el.scrollIntoView?.({ block: 'nearest' }), 300);
      }
    },
  }));

  // Re-measure height whenever text changes (covers programmatic updates like appendText)
  useEffect(() => {
    autoResize();
  }, [text, autoResize]);

  // Othex: a reply whose "@[Name]" was edited away is no longer a reply.
  useEffect(() => {
    if (reply && !text.includes(mentionToken(reply.name))) setReply(null);
  }, [reply, text]);

  // Othex: keep the draft as it changes (never on open, so a draft whose send is
  // still out is not overwritten by an empty composer).
  const savedRef = useRef({ text, reply });
  useEffect(() => {
    if (!draftKey) return;
    if (savedRef.current.text === text && savedRef.current.reply === reply) return;
    savedRef.current = { text, reply };
    saveDraft(draftKey, text, reply);
  }, [draftKey, text, reply]);

  // Othex: a send that failed after this composer reopened puts its text back
  // (what was typed since stays after it).
  useEffect(() => {
    if (!draftKey) return;
    return onDraftRestored(draftKey, (restored, restoredReply) => {
      savedRef.current = { text: restored, reply: restoredReply };
      setReply(restoredReply);
      commitText({ text: restored, caret: restored.length });
    });
  }, [draftKey, commitText]);

  // Calculate character limits based on conversation type
  const limits = useMemo(() => {
    if (conversationType === 'contact') {
      return {
        warningAt: DM_WARNING_THRESHOLD,
        dangerAt: DM_HARD_LIMIT, // Same as hard limit for DMs (no intermediate red zone)
        hardLimit: DM_HARD_LIMIT,
      };
    } else if (conversationType === 'channel') {
      // Channel hard limit = 156 bytes - senderName bytes - 2 (for ": " separator)
      const nameByteLen = senderName ? byteLen(senderName) : 10;
      const hardLimit = Math.max(1, CHANNEL_HARD_LIMIT - nameByteLen - 2);
      return {
        warningAt: CHANNEL_WARNING_THRESHOLD,
        dangerAt: Math.max(1, hardLimit - CHANNEL_DANGER_BUFFER),
        hardLimit,
      };
    }
    return null; // Raw/other - no limits
  }, [conversationType, senderName]);

  // UTF-8 byte length of the current text (LoRa packets are byte-constrained)
  const textByteLen = useMemo(() => byteLen(text), [text]);

  // Determine current limit state
  const { limitState, warningMessage } = useMemo((): {
    limitState: LimitState;
    warningMessage: string | null;
  } => {
    if (!limits) return { limitState: 'normal', warningMessage: null };

    if (textByteLen >= limits.hardLimit) {
      return { limitState: 'error', warningMessage: 'likely truncated by radio' };
    }
    if (textByteLen >= limits.dangerAt) {
      return { limitState: 'danger', warningMessage: 'may impact multi-repeater hop delivery' };
    }
    if (textByteLen >= limits.warningAt) {
      return { limitState: 'warning', warningMessage: 'may impact multi-repeater hop delivery' };
    }
    return { limitState: 'normal', warningMessage: null };
  }, [textByteLen, limits]);

  const remaining = limits ? limits.hardLimit - textByteLen : 0;

  // Othex: paste, drop or pick an image; its meshpic link goes in at the caret.
  const meshpic = useMeshpicComposer({
    textareaRef,
    commit: commitText,
    disabled: disabled || sending || conversationType === 'raw',
    hardLimit: limits?.hardLimit ?? null,
    // Othex: an image waiting in the sheet belongs to this conversation's draft
    initialFile: draftKey ? getDraftImage(draftKey) : null,
    onFileChange: draftKey ? (f) => setDraftImage(draftKey, f) : undefined,
  });

  const handleSubmit = useCallback(
    async (e: FormEvent) => {
      e.preventDefault();
      const trimmed = text.trim();
      if (!trimmed || sending || disabled || sendBlocked) return;

      // Othex: the draft this send came from, captured now (a send may finish later)
      const key = draftKey;
      const sentReply = reply;
      if (key) beginSend(key, text, sentReply);
      setSending(true);
      try {
        const sent = await onSend(trimmed);
        if (key) {
          settleSend(key, trimmed, true);
          if (sentReply && trimmed.includes(mentionToken(sentReply.name))) {
            recordSentQuote(key, sent ? sent.id : null, trimmed, sentReply);
          }
        }
        setText('');
        setReply(null); // Othex
        mention.close(); // Othex
      } catch (err) {
        if (key) settleSend(key, trimmed, false); // Othex: the draft stays
        console.error('Failed to send message:', err);
        const description = err instanceof Error ? err.message : 'Check radio connection';
        const isRadioNoResponse =
          err instanceof Error && err.message.toLowerCase().includes(RADIO_NO_RESPONSE_SNIPPET);
        toast.error(isRadioNoResponse ? 'Radio did not confirm send' : 'Failed to send message', {
          description,
        });
        return;
      } finally {
        setSending(false);
      }
      // Refocus after React re-enables the textarea
      setTimeout(() => textareaRef.current?.focus(), 0);
    },
    [text, sending, disabled, sendBlocked, onSend, mention, draftKey, reply]
  );

  const handleChange = useCallback(
    (e: ChangeEvent<HTMLTextAreaElement>) => {
      const input = e.target;
      const raw = input.value;
      // Othex: a phone keyboard's Enter while the "@" list is open picks the name.
      const inputType = (e.nativeEvent as InputEvent | undefined)?.inputType;
      if (mention.takeLineBreak(raw, input.selectionStart, inputType)) return;
      mention.update(raw, input.selectionStart, input.selectionEnd); // Othex: "@" list follows the caret
      // Skip replacement during IME / dead-key composition to avoid garbling interim input
      if (!e.nativeEvent || (e.nativeEvent as InputEvent).isComposing) {
        setText(raw);
        return;
      }
      if (getTextReplaceEnabled()) {
        // Othex: screen names in "@[Name]" are left exactly as the radio knows them.
        const mapJson = getTextReplaceMapJson();
        const result = replaceOutsideMentions(raw, input.selectionStart ?? raw.length, (seg, pos) =>
          applyTextReplacements(seg, pos, mapJson)
        );
        if (result) {
          // Othex: text and caret together (layout effect), so no later caret is overwritten.
          commitText({ text: result.text, caret: result.cursor });
          mention.update(result.text, result.cursor); // Othex
          return;
        }
      }
      setText(raw);
    },
    [mention, commitText]
  );

  const handleKeyDown = useCallback(
    (e: KeyboardEvent<HTMLTextAreaElement>) => {
      if (mention.onKeyDown(e)) return; // Othex: "@" list keys (only while it is open)
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        handleSubmit(e as unknown as FormEvent);
      }
      // Shift+Enter falls through naturally and inserts a newline
    },
    [handleSubmit, mention]
  );

  const canSubmit = text.trim().length > 0;

  // Show counter for messages (not raw).
  // Desktop: always visible. Mobile: only show count after 100 characters.
  const showCharCounter = limits !== null;
  // Othex: on small screens the count shows from the warning zone (or past 80 bytes).
  const showMobileCounterValue =
    limits !== null && (textByteLen >= Math.min(80, limits.warningAt) || limitState !== 'normal');

  return (
    <form
      className="message-input-shell px-4 py-2.5 border-t border-border flex flex-col gap-1"
      onSubmit={handleSubmit}
      autoComplete="off"
    >
      {reply && (
        <div
          className="flex items-center gap-2 rounded-md bg-muted/50 pl-3 text-sm text-muted-foreground"
          data-testid="composer-reply"
        >
          <div className="min-w-0 flex-1 py-1.5">
            <div className="text-xs">Replying to {reply.name}</div>
            {reply.excerpt && <div className="truncate text-foreground/80">{reply.excerpt}</div>}
          </div>
          <button
            type="button"
            onClick={() => {
              setReply(null);
              textareaRef.current?.focus();
            }}
            aria-label="Cancel reply"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md hover:bg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            ×
          </button>
        </div>
      )}
      <div className="relative flex gap-2 items-end" /* Othex: anchors the "@" list */>
        {mention.picker /* Othex */}
        {conversationType !== 'raw' && meshpic.button /* Othex: add an image */}
        <textarea
          ref={textareaRef}
          name="chat-message-input"
          aria-label={placeholder || 'Type a message'}
          data-lpignore="true"
          data-1p-ignore="true"
          data-bwignore="true"
          rows={1}
          value={text}
          onChange={handleChange}
          onKeyDown={handleKeyDown}
          {
            ...mention.textareaProps /* Othex */
          }
          {
            ...(conversationType !== 'raw' ? meshpic.textareaProps : {}) /* Othex: images */
          }
          onSelect={(e) =>
            mention.update(
              e.currentTarget.value,
              e.currentTarget.selectionStart,
              e.currentTarget.selectionEnd
            )
          }
          onBlur={mention.close /* Othex */}
          placeholder={placeholder || 'Type a message...'}
          disabled={disabled || sending}
          className={cn(
            'flex-1 min-w-0 resize-none overflow-y-auto',
            'rounded-md border border-input bg-background px-3 py-2 text-base ring-offset-background',
            'placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
            'disabled:cursor-not-allowed disabled:opacity-50 md:text-sm'
          )}
          style={{ minHeight: '40px', maxHeight: '160px' }}
        />
        <Button
          type="submit"
          disabled={disabled || sending || !canSubmit || sendBlocked}
          title={sendBlockedReason ?? undefined}
          className="flex-shrink-0 min-h-[44px]"
        >
          {sending ? 'Sending...' : 'Send'}
        </Button>
      </div>
      {meshpic.sheet /* Othex */}
      {(sendBlockedReason || footer) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[0.8125rem] text-muted-foreground">
          {sendBlockedReason && (
            <span role="status" data-testid="composer-blocked">
              {sendBlockedReason}
            </span>
          )}
          {footer}
        </div>
      )}
      {showCharCounter && (
        <>
          <div className="hidden sm:flex items-center justify-end gap-2 text-xs">
            <span
              className={cn(
                'tabular-nums',
                limitState === 'error' || limitState === 'danger'
                  ? 'text-destructive font-medium'
                  : limitState === 'warning'
                    ? 'text-warning'
                    : 'text-muted-foreground'
              )}
            >
              {textByteLen}/{limits!.hardLimit}
              {remaining < 0 && ` (${remaining})`}
            </span>
            {warningMessage && (
              <span className={cn(limitState === 'error' ? 'text-destructive' : 'text-warning')}>
                — {warningMessage}
              </span>
            )}
          </div>

          {(showMobileCounterValue || warningMessage) && (
            <div className="flex sm:hidden items-center justify-end gap-2 text-xs">
              {showMobileCounterValue && (
                <span
                  className={cn(
                    'tabular-nums',
                    limitState === 'error' || limitState === 'danger'
                      ? 'text-destructive font-medium'
                      : limitState === 'warning'
                        ? 'text-warning'
                        : 'text-muted-foreground'
                  )}
                >
                  {textByteLen}/{limits!.hardLimit}
                  {remaining < 0 && ` (${remaining})`}
                </span>
              )}
              {warningMessage && (
                <span className={cn(limitState === 'error' ? 'text-destructive' : 'text-warning')}>
                  — {warningMessage}
                </span>
              )}
            </div>
          )}
        </>
      )}
    </form>
  );
});

// Othex: the quoted line above a reply bubble ("@[Name] ..." messages). Only
// shown here; nothing changes on air.

import type { Message } from '../../types';
import { draftKey } from './drafts';
import { findQuote, leadingMention, messageBody, type Quote } from './quotes';

function conversationOf(msg: Message): string | null {
  if (!msg.conversation_key) return null;
  return draftKey(msg.type === 'CHAN' ? 'channel' : 'contact', msg.conversation_key);
}

/** Message id -> quote, for every reply in the list whose answered line is known. */
export function quotesFor(
  messages: readonly Message[],
  ownNames: readonly (string | null | undefined)[]
): Map<number, Quote> {
  const own = ownNames.filter((n): n is string => !!n);
  const out = new Map<number, Quote>();
  for (let i = 0; i < messages.length; i++) {
    const msg = messages[i];
    if (!leadingMention(messageBody(msg))) continue;
    const conversation = conversationOf(msg);
    if (!conversation) continue;
    const quote = findQuote(messages, i, conversation, own);
    if (quote) out.set(msg.id, quote);
  }
  return out;
}

export function QuotedLine({ quote }: { quote: Quote }) {
  return (
    <div
      className="mb-1 rounded-md bg-surface-2 px-2.5 py-1.5 text-[0.8125rem] leading-snug text-muted-foreground"
      data-testid="quoted-line"
    >
      <span className="text-foreground/80">{quote.name}</span>
      <span className="block truncate">{quote.excerpt}</span>
    </div>
  );
}

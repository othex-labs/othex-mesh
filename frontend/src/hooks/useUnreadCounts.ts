import { useState, useCallback, useEffect, useRef } from 'react';
import { api } from '../api';
import {
  getLastMessageTimes,
  setLastMessageTime,
  renameConversationTimeKey,
  getStateKey,
  type ConversationTimes,
} from '../utils/conversationState';
import type { Channel, Contact, Conversation, Message, UnreadCounts } from '../types';
import { takePrefetchOrFetch } from '../prefetch';
// Othex: read only while really looked at; read state from other devices
import { onOthexChatEvent, parseReadStateEvent, READ_STATE_EVENT } from '../othex/chat/chatEvents';
import { notePreview, syncPreviews } from '../othex/chat/previews'; // Othex
import { readGateOpen, useReadGate } from '../othex/chat/readGate';

type UnreadTrackedConversation = Conversation & { type: 'channel' | 'contact' };

function isUnreadTrackedConversation(
  conversation: Conversation | null
): conversation is UnreadTrackedConversation {
  return conversation?.type === 'channel' || conversation?.type === 'contact';
}

interface UseUnreadCountsResult {
  unreadCounts: Record<string, number>;
  /** Tracks which conversations have unread messages that mention the user */
  mentions: Record<string, boolean>;
  lastMessageTimes: ConversationTimes;
  unreadLastReadAts: Record<string, number | null>;
  /** stateKey -> id of the oldest unread message, for placing the unread divider. */
  firstUnreadIds: Record<string, number | null>;
  recordMessageEvent: (args: {
    msg: Message;
    activeConversation: boolean;
    isNewMessage: boolean;
    hasMention?: boolean;
  }) => void;
  renameConversationState: (oldStateKey: string, newStateKey: string) => void;
  removeConversationState: (stateKey: string) => void;
  markAllRead: () => void;
  refreshUnreads: () => Promise<void>;
}

export function useUnreadCounts(
  channels: Channel[],
  contacts: Contact[],
  activeConversation: Conversation | null,
  // Othex: false while another page hides the chat pane, so the active
  // conversation is not "being viewed" (unreads count, nothing marked read).
  conversationVisible = true
): UseUnreadCountsResult {
  const [unreadCounts, setUnreadCounts] = useState<Record<string, number>>({});
  const [mentions, setMentions] = useState<Record<string, boolean>>({});
  const [lastMessageTimes, setLastMessageTimes] = useState<ConversationTimes>(getLastMessageTimes);
  const [unreadLastReadAts, setUnreadLastReadAts] = useState<Record<string, number | null>>({});
  const [firstUnreadIds, setFirstUnreadIds] = useState<Record<string, number | null>>({});

  // Track active conversation via ref so applyUnreads can filter without
  // destabilizing the callback chain (avoids re-creating fetchUnreads on
  // every conversation switch).
  // Othex: "viewing" also needs the tab visible and focused and the list at the
  // newest messages (see othex/chat/readGate).
  const activeStateKey = isUnreadTrackedConversation(activeConversation)
    ? getStateKey(activeConversation.type, activeConversation.id)
    : null;
  const readGate = useReadGate(activeStateKey);
  const viewing = conversationVisible && readGate;
  const activeConvRef = useRef(activeConversation);
  activeConvRef.current = viewing ? activeConversation : null; // Othex
  const conversationVisibleRef = useRef(conversationVisible); // Othex
  conversationVisibleRef.current = conversationVisible;
  const activeStateKeyRef = useRef(activeStateKey); // Othex
  activeStateKeyRef.current = activeStateKey;

  // Apply unreads data to state, filtering out the active conversation
  // (the user is already viewing it, so its count should stay at 0).
  const applyUnreads = useCallback((data: UnreadCounts) => {
    const ac = activeConvRef.current;
    const activeKey = isUnreadTrackedConversation(ac) ? getStateKey(ac.type, ac.id) : null;

    if (activeKey) {
      const counts = { ...data.counts };
      const mentionsData = { ...data.mentions };
      delete counts[activeKey];
      delete mentionsData[activeKey];
      setUnreadCounts(counts);
      setMentions(mentionsData);
    } else {
      setUnreadCounts(data.counts);
      setMentions(data.mentions);
    }

    setUnreadLastReadAts(data.last_read_ats);
    setFirstUnreadIds(data.first_unread_ids ?? {});

    if (Object.keys(data.last_message_times).length > 0) {
      for (const [key, ts] of Object.entries(data.last_message_times)) {
        setLastMessageTime(key, ts);
      }
      setLastMessageTimes(getLastMessageTimes());
    }
  }, []);

  // Fetch unreads from the server-side endpoint.
  // Also re-marks the active conversation as read so the server's last_read_at
  // stays current (otherwise subsequent fetches would re-report the same unreads).
  const fetchUnreads = useCallback(async () => {
    void syncPreviews(); // Othex: chat list previews follow every refresh
    try {
      applyUnreads(await api.getUnreads());
    } catch (err) {
      console.error('Failed to fetch unreads:', err);
    }
    const ac = activeConvRef.current;
    if (ac?.type === 'channel') {
      api.markChannelRead(ac.id).catch(() => {});
    } else if (ac?.type === 'contact') {
      api.markContactRead(ac.id).catch(() => {});
    }
  }, [applyUnreads]);

  // On mount, consume the prefetched promise (started in index.html before
  // React loaded) or fall back to a fresh fetch.
  // Re-fetch when channel/contact count changes mid-session (new sync, cracker
  // channel created, etc.). Skip only the very first run of this effect; after
  // that, any count change should trigger a refresh, even if the other
  // collection is still empty.
  const channelsLen = channels.length;
  const contactsLen = contacts.length;
  const hasObservedCountsRef = useRef(false);
  useEffect(() => {
    takePrefetchOrFetch('unreads', api.getUnreads)
      .then(applyUnreads)
      .catch((err) => {
        console.error('Failed to fetch unreads:', err);
      });
  }, [applyUnreads]);
  useEffect(() => {
    if (!hasObservedCountsRef.current) {
      hasObservedCountsRef.current = true;
      return;
    }
    fetchUnreads();
  }, [channelsLen, contactsLen, fetchUnreads]);

  // Mark conversation as read when user views it
  // Calls server API to persist read state across devices
  useEffect(() => {
    if (viewing && isUnreadTrackedConversation(activeConversation)) {
      const key = getStateKey(activeConversation.type, activeConversation.id);

      // Update local state immediately for responsive UI
      setUnreadCounts((prev) => {
        if (prev[key]) {
          const next = { ...prev };
          delete next[key];
          return next;
        }
        return prev;
      });

      // Also clear mentions for this conversation
      setMentions((prev) => {
        if (prev[key]) {
          const next = { ...prev };
          delete next[key];
          return next;
        }
        return prev;
      });

      // Persist to server (fire-and-forget, errors logged but not blocking)
      if (activeConversation.type === 'channel') {
        api.markChannelRead(activeConversation.id).catch((err) => {
          console.error('Failed to mark channel as read on server:', err);
        });
      } else if (activeConversation.type === 'contact') {
        api.markContactRead(activeConversation.id).catch((err) => {
          console.error('Failed to mark contact as read on server:', err);
        });
      }
    }
  }, [activeConversation, viewing]); // Othex: viewing, not just visible

  // Othex: a message that arrives while the conversation is being looked at is
  // read; tell the server shortly after (one call per conversation for a burst).
  // The conversation is the one the message belongs to, captured when it arrived;
  // leaving it sends the update at once.
  const markSoonRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingReadsRef = useRef(new Map<string, { type: 'channel' | 'contact'; id: string }>());
  const flushPendingReads = useCallback(() => {
    if (markSoonRef.current) clearTimeout(markSoonRef.current);
    markSoonRef.current = null;
    const pending = [...pendingReadsRef.current.values()];
    pendingReadsRef.current.clear();
    for (const conv of pending) {
      if (conv.type === 'channel') api.markChannelRead(conv.id).catch(() => {});
      else api.markContactRead(conv.id).catch(() => {});
    }
  }, []);
  const markReadSoon = useCallback(
    (stateKey: string, conv: { type: 'channel' | 'contact'; id: string }) => {
      pendingReadsRef.current.set(stateKey, conv);
      if (markSoonRef.current) clearTimeout(markSoonRef.current);
      markSoonRef.current = setTimeout(flushPendingReads, 1500);
    },
    [flushPendingReads]
  );
  useEffect(() => {
    // Switching away (or unmounting) sends what was read in the old conversation.
    if (pendingReadsRef.current.size > 0) flushPendingReads();
  }, [activeStateKey, flushPendingReads]);
  useEffect(() => () => flushPendingReads(), [flushPendingReads]);

  // Othex: read state changed on the server (this or another device).
  useEffect(
    () =>
      onOthexChatEvent(READ_STATE_EVENT, (data) => {
        const ev = parseReadStateEvent(data);
        if (!ev) return;
        if (ev.type === 'all') {
          api
            .getUnreads()
            .then(applyUnreads)
            .catch((err) => console.error('Failed to fetch unreads:', err));
          return;
        }
        const key = getStateKey(ev.type, ev.key as string);
        const drop = <T>(prev: Record<string, T>) => {
          if (!(key in prev)) return prev;
          const next = { ...prev };
          delete next[key];
          return next;
        };
        setUnreadCounts(drop);
        setMentions(drop);
        // The open conversation keeps its "new messages" line while it is read.
        if (key !== activeStateKeyRef.current) {
          setFirstUnreadIds(drop);
          setUnreadLastReadAts((prev) =>
            prev[key] === ev.last_read_at ? prev : { ...prev, [key]: ev.last_read_at }
          );
        }
      }),
    [applyUnreads]
  );

  const incrementUnread = useCallback(
    (stateKey: string, messageId: number, hasMention?: boolean) => {
      setUnreadCounts((prev) => ({
        ...prev,
        [stateKey]: (prev[stateKey] || 0) + 1,
      }));
      // Counts move live over the socket, but first_unread_ids only arrives with a
      // full /unreads fetch. Without seeding it here, a conversation that goes from
      // read to unread while the app is open has a count but no boundary, and the
      // divider silently never renders. Only the transition matters: once a
      // boundary exists, later messages are not the *first* unread.
      setFirstUnreadIds((prev) =>
        prev[stateKey] != null ? prev : { ...prev, [stateKey]: messageId }
      );
      if (hasMention) {
        setMentions((prev) => ({
          ...prev,
          [stateKey]: true,
        }));
      }
    },
    []
  );

  const recordMessageEvent = useCallback(
    ({
      msg,
      activeConversation: isActiveConversation,
      isNewMessage,
      hasMention,
    }: {
      msg: Message;
      activeConversation: boolean;
      isNewMessage: boolean;
      hasMention?: boolean;
    }) => {
      let stateKey: string | null = null;
      if (msg.type === 'CHAN' && msg.conversation_key) {
        stateKey = getStateKey('channel', msg.conversation_key);
      } else if (msg.type === 'PRIV' && msg.conversation_key) {
        stateKey = getStateKey('contact', msg.conversation_key);
      }

      if (!stateKey) {
        return;
      }

      const timestamp = msg.received_at || Math.floor(Date.now() / 1000);
      notePreview(msg); // Othex: chat list preview line
      const updated = setLastMessageTime(stateKey, timestamp);
      setLastMessageTimes(updated);

      const viewed =
        isActiveConversation && conversationVisibleRef.current && readGateOpen(stateKey); // Othex
      if (!viewed && !msg.outgoing && isNewMessage) {
        incrementUnread(stateKey, msg.id, hasMention);
      } else if (viewed && !msg.outgoing && isNewMessage && msg.conversation_key) {
        markReadSoon(stateKey, {
          type: msg.type === 'CHAN' ? 'channel' : 'contact',
          id: msg.conversation_key,
        }); // Othex
      }
    },
    [incrementUnread, markReadSoon]
  );

  const renameConversationState = useCallback((oldStateKey: string, newStateKey: string) => {
    if (oldStateKey === newStateKey) return;

    setUnreadCounts((prev) => {
      if (!(oldStateKey in prev)) return prev;
      const next = { ...prev };
      next[newStateKey] = (next[newStateKey] || 0) + next[oldStateKey];
      delete next[oldStateKey];
      return next;
    });

    setMentions((prev) => {
      if (!(oldStateKey in prev)) return prev;
      const next = { ...prev };
      next[newStateKey] = next[newStateKey] || next[oldStateKey];
      delete next[oldStateKey];
      return next;
    });

    setFirstUnreadIds((prev) => {
      if (!(oldStateKey in prev)) return prev;
      const next = { ...prev };
      next[newStateKey] = next[newStateKey] ?? next[oldStateKey];
      delete next[oldStateKey];
      return next;
    });

    setLastMessageTimes(renameConversationTimeKey(oldStateKey, newStateKey));
  }, []);

  const removeConversationState = useCallback((stateKey: string) => {
    setUnreadCounts((prev) => {
      if (!(stateKey in prev)) return prev;
      const next = { ...prev };
      delete next[stateKey];
      return next;
    });
    setMentions((prev) => {
      if (!(stateKey in prev)) return prev;
      const next = { ...prev };
      delete next[stateKey];
      return next;
    });
    setFirstUnreadIds((prev) => {
      if (!(stateKey in prev)) return prev;
      const next = { ...prev };
      delete next[stateKey];
      return next;
    });
    setUnreadLastReadAts((prev) => {
      if (!(stateKey in prev)) return prev;
      const next = { ...prev };
      delete next[stateKey];
      return next;
    });
  }, []);

  // Mark all conversations as read
  // Calls single bulk API endpoint to persist read state
  // Othex: snapshot what was cleared so a failed write can put it back.
  const readStateRef = useRef({ unreadCounts, mentions, unreadLastReadAts, firstUnreadIds });
  readStateRef.current = { unreadCounts, mentions, unreadLastReadAts, firstUnreadIds };
  const markAllRead = useCallback(() => {
    const before = readStateRef.current;
    // Update local state immediately
    setUnreadCounts({});
    setMentions({});
    setUnreadLastReadAts({});
    setFirstUnreadIds({});

    // Persist to server with single bulk request
    api.markAllRead().catch((err) => {
      console.error('Failed to mark all as read on server:', err);
      // Othex: restore, adding anything that arrived since
      setUnreadCounts((now) => {
        const next = { ...now };
        for (const [k, n] of Object.entries(before.unreadCounts)) next[k] = (next[k] || 0) + n;
        return next;
      });
      setMentions((now) => ({ ...before.mentions, ...now }));
      setUnreadLastReadAts((now) => ({ ...before.unreadLastReadAts, ...now }));
      setFirstUnreadIds((now) => ({ ...before.firstUnreadIds, ...now }));
    });
  }, []);

  return {
    unreadCounts,
    mentions,
    lastMessageTimes,
    unreadLastReadAts,
    firstUnreadIds,
    recordMessageEvent,
    renameConversationState,
    removeConversationState,
    markAllRead,
    refreshUnreads: fetchUnreads,
  };
}

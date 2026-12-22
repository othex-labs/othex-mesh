import { useEffect, useRef, useCallback } from 'react';
import type { Channel, HealthStatus, Contact, Message, MessagePath, RawPacket } from './types';
import { parseWsEvent } from './wsEvents';
import { refreshRadiosAfterChange } from './othex/radioChoice'; // Othex
import { invalidateHeard } from './othex/HeardBy'; // Othex
import {
  applyAnalyzerSwitchEvent,
  applyMeshHeardEvent,
  markAnalyzerSwitchStale,
  noteMeshHeardSocketOpen,
  refreshMeshHeard,
} from './othex/chat/meshHeard'; // Othex 1.1.7
import { handleSocketClose } from './othex/session'; // Othex
import { applyDeletedEvent, isDeletedEvent, isHidden } from './othex/deletedMessages'; // Othex
import { handleOthexChatEvent } from './othex/chat/chatEvents'; // Othex
import { NODE_WATCH_EVENT, showNodeWatchToast } from './othex/nodeWatch'; // Othex 1.2.0
import { invalidateWatchLine } from './othex/chat/watchLine'; // Othex 1.2.0
import {
  PROBE_TIMEOUT_MS,
  isOverdue,
  noteRadioConnected,
  noteSocketActivity,
  noteSocketClosed,
  noteSocketConnecting,
  noteSocketOpen,
  noteSocketStale,
  notePacket,
  refreshStatus,
} from './othex/capabilities'; // Othex: server reachable / stale heartbeat

interface ErrorEvent {
  message: string;
  details?: string;
}

interface SuccessEvent {
  message: string;
  details?: string;
}

export interface UseWebSocketOptions {
  onHealth?: (health: HealthStatus) => void;
  onMessage?: (message: Message) => void;
  onContact?: (contact: Contact) => void;
  onContactResolved?: (previousPublicKey: string, contact: Contact) => void;
  onContactDeleted?: (publicKey: string) => void;
  onChannel?: (channel: Channel) => void;
  onChannelDeleted?: (key: string) => void;
  onRawPacket?: (packet: RawPacket) => void;
  onMessageAcked?: (
    messageId: number,
    ackCount: number,
    paths?: MessagePath[],
    packetId?: number | null
  ) => void;
  onError?: (error: ErrorEvent) => void;
  onSuccess?: (success: SuccessEvent) => void;
  onReconnect?: () => void;
  /** Othex: a message was deleted from the archive (any device). */
  othexOnMessageDeleted?: (messageId: number) => void;
  /** Othex: a deleted message was restored (Undo, any device). */
  othexOnMessageRestored?: (message: Message | null) => void;
}

export function useWebSocket(options: UseWebSocketOptions) {
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimeoutRef = useRef<number | null>(null);
  const shouldReconnectRef = useRef(true);
  const hasConnectedRef = useRef(false);
  const probeTimerRef = useRef<number | null>(null); // Othex: wake-up ping deadline

  // Store options in ref to avoid stale closures in WebSocket handlers.
  // The onmessage callback captures this ref, and we keep the ref updated
  // with the latest handlers. This way, even though the WebSocket connection
  // is only created once, it always calls the current handlers.
  const optionsRef = useRef<UseWebSocketOptions>(options);

  // Keep the ref updated with latest options
  useEffect(() => {
    optionsRef.current = options;
  }, [options]);

  // Connect function - uses ref for handlers to avoid stale closures
  // No dependencies needed since we access handlers through ref
  const connect = useCallback(() => {
    // Determine WebSocket URL based on current location
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    // Resolve relative to the page so sub-path reverse proxies work
    const base = new URL('./api/ws', window.location.href);
    const wsUrl = `${protocol}//${base.host}${base.pathname}`;

    const ws = new WebSocket(wsUrl);
    noteSocketConnecting(); // Othex

    ws.onopen = () => {
      noteSocketOpen(); // Othex
      noteMeshHeardSocketOpen(); // Othex 1.2.0: the first open too, not only reconnects
      // Connection established (or re-established after disconnect)
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
        reconnectTimeoutRef.current = null;
      }
      if (hasConnectedRef.current) {
        optionsRef.current.onReconnect?.();
        refreshMeshHeard(); // Othex 1.1.7: "mesh N" events may have been missed
      }
      hasConnectedRef.current = true;
    };

    ws.onclose = (event?: CloseEvent) => {
      // Connection lost — will auto-reconnect after delay
      // Othex: a socket dropped as stale may close after its replacement opened
      if (wsRef.current && wsRef.current !== ws) return;
      wsRef.current = null;
      if (probeTimerRef.current !== null) {
        clearTimeout(probeTimerRef.current);
        probeTimerRef.current = null;
      }
      noteSocketClosed(); // Othex
      markAnalyzerSwitchStale(); // Othex 1.2.0: switch events may be missed now

      if (!shouldReconnectRef.current) {
        return;
      }
      // Othex: a closed or refused session goes back to the login page
      void handleSocketClose(event?.code);

      // Reconnect after 3 seconds
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
      }
      reconnectTimeoutRef.current = window.setTimeout(() => {
        // Reconnect attempt after disconnect
        connect();
      }, 3000);
    };

    ws.onerror = (error) => {
      console.error('WebSocket error:', error);
    };

    ws.onmessage = (event) => {
      // Othex: any traffic (pongs included) proves the server is there
      noteSocketActivity();
      if (probeTimerRef.current !== null) {
        clearTimeout(probeTimerRef.current);
        probeTimerRef.current = null;
      }
      try {
        const msg = parseWsEvent(event.data);
        // Access handlers through ref to always use current versions
        const handlers = optionsRef.current;

        switch (msg.type) {
          case 'health':
            noteRadioConnected(!!(msg.data as HealthStatus)?.radio_connected); // Othex
            handlers.onHealth?.(msg.data as HealthStatus);
            break;
          case 'message':
            // Othex: a message deleted from the archive never shows, chimes or alerts
            if (isHidden((msg.data as Message).id)) break;
            handlers.onMessage?.(msg.data as Message);
            break;
          case 'contact':
            handlers.onContact?.(msg.data as Contact);
            break;
          case 'contact_resolved': {
            const resolved = msg.data as {
              previous_public_key: string;
              contact: Contact;
            };
            handlers.onContactResolved?.(resolved.previous_public_key, resolved.contact);
            break;
          }
          case 'channel':
            handlers.onChannel?.(msg.data as Channel);
            break;
          case 'contact_deleted':
            handlers.onContactDeleted?.((msg.data as { public_key: string }).public_key);
            break;
          case 'channel_deleted':
            handlers.onChannelDeleted?.((msg.data as { key: string }).key);
            break;
          case 'raw_packet':
            notePacket(); // Othex: "last packet" in the More sheet
            handlers.onRawPacket?.(msg.data as RawPacket);
            break;
          case 'message_acked': {
            const ackData = msg.data as {
              message_id: number;
              ack_count: number;
              paths?: MessagePath[];
              packet_id?: number | null;
            };
            handlers.onMessageAcked?.(
              ackData.message_id,
              ackData.ack_count,
              ackData.paths,
              ackData.packet_id
            );
            break;
          }
          case 'error':
            // Othex: a queue hold shows as a lasting banner, so fetch it now
            if (/queued messages/i.test((msg.data as ErrorEvent)?.message ?? '')) {
              void refreshStatus();
            }
            handlers.onError?.(msg.data as ErrorEvent);
            break;
          case 'success':
            handlers.onSuccess?.(msg.data as SuccessEvent);
            break;
          case 'pong':
            // Heartbeat response (Othex: counted above as activity)
            break;
          case 'unknown':
            if (msg.rawType === 'othex_radio') {
              void refreshRadiosAfterChange(); // Othex: a radio or the default radio changed
              break;
            }
            if (msg.rawType && isDeletedEvent(msg.rawType)) {
              // Othex: a message was deleted from the archive or restored, on any device
              const id = applyDeletedEvent(msg.rawType, msg.data);
              if (id !== null && msg.rawType === 'othex_message_deleted') {
                handlers.othexOnMessageDeleted?.(id);
              } else if (id !== null) {
                handlers.othexOnMessageRestored?.(
                  (msg.data as { message?: Message } | null)?.message ?? null
                );
              }
              break;
            }
            if (msg.rawType === 'othex_mesh_heard') {
              applyMeshHeardEvent(msg.data); // Othex 1.1.7: the mesh analyzer saw our send
              break;
            }
            if (msg.rawType === 'othex_analyzer_lookups') {
              applyAnalyzerSwitchEvent(msg.data); // Othex 1.1.7: the switch changed
              break;
            }
            if (msg.rawType === 'othex_heard') {
              // Othex: a radio recorded hearing a message: refresh its heard-by line
              invalidateHeard(Number((msg.data as { message_id?: unknown })?.message_id));
              break;
            }
            if (msg.rawType === NODE_WATCH_EVENT) {
              showNodeWatchToast(msg.data); // Othex 1.2.0: a favorite went quiet or is back
              invalidateWatchLine(); // and its chat-list line is asked again
              break;
            }
            if (handleOthexChatEvent(msg.rawType, msg.data)) break; // Othex: chat events
            console.warn('Unknown WebSocket message type:', msg.rawType);
        }
      } catch (e) {
        console.error('Failed to parse WebSocket message:', e);
      }
    };

    wsRef.current = ws;
  }, []); // No dependencies - handlers accessed through ref

  useEffect(() => {
    shouldReconnectRef.current = true;
    connect();

    // Othex: an open socket that stopped answering is dropped so it reconnects
    const dropStale = () => {
      noteSocketStale();
      markAnalyzerSwitchStale(); // Othex 1.2.0
      const ws = wsRef.current;
      if (ws) {
        wsRef.current = null;
        ws.close();
        // onclose schedules the reconnect; some engines never fire it for a dead link
        if (!reconnectTimeoutRef.current && shouldReconnectRef.current) {
          reconnectTimeoutRef.current = window.setTimeout(() => {
            reconnectTimeoutRef.current = null;
            if (!wsRef.current) connect();
          }, 3000);
        }
      }
    };

    // Ping every 30 seconds to keep connection alive
    const pingInterval = setInterval(() => {
      if (isOverdue()) {
        dropStale(); // Othex: pongs overdue
        return;
      }
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send('ping');
      }
    }, 30000);

    // Othex: after sleep, a hidden tab or a network change, check right away
    const probe = () => {
      if (document.visibilityState === 'hidden') return;
      const ws = wsRef.current;
      if (!ws) {
        if (reconnectTimeoutRef.current) {
          clearTimeout(reconnectTimeoutRef.current);
          reconnectTimeoutRef.current = null;
        }
        if (shouldReconnectRef.current) connect();
        return;
      }
      if (ws.readyState !== WebSocket.OPEN || probeTimerRef.current !== null) return;
      if (isOverdue()) {
        dropStale();
        return;
      }
      try {
        ws.send('ping');
      } catch {
        dropStale();
        return;
      }
      probeTimerRef.current = window.setTimeout(() => {
        probeTimerRef.current = null;
        if (wsRef.current === ws) dropStale();
      }, PROBE_TIMEOUT_MS);
    };
    document.addEventListener('visibilitychange', probe);
    window.addEventListener('pageshow', probe);
    window.addEventListener('online', probe);
    window.addEventListener('focus', probe);

    return () => {
      shouldReconnectRef.current = false;
      clearInterval(pingInterval);
      document.removeEventListener('visibilitychange', probe);
      window.removeEventListener('pageshow', probe);
      window.removeEventListener('online', probe);
      window.removeEventListener('focus', probe);
      if (probeTimerRef.current !== null) {
        clearTimeout(probeTimerRef.current);
        probeTimerRef.current = null;
      }
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
        reconnectTimeoutRef.current = null;
      }
      if (wsRef.current) {
        wsRef.current.close();
      }
    };
  }, [connect]);
}

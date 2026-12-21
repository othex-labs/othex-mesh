import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Cable,
  ChartNetwork,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  LockOpen,
  Logs,
  Map,
  Search as SearchIcon,
  SquarePen,
  Trash2,
  X,
} from 'lucide-react';
import {
  CONTACT_TYPE_ROOM,
  CONTACT_TYPE_REPEATER,
  type Contact,
  type Channel,
  type Conversation,
} from '../types';
import {
  buildSidebarSectionSortOrders,
  FAVORITES_SORT_CYCLE,
  getStateKey,
  loadLegacyLocalStorageSortOrder,
  loadLocalStorageSidebarSectionSortOrders,
  saveLocalStorageSidebarSectionSortOrders,
  type ConversationTimes,
  type SidebarSectionSortOrders,
  type SidebarSortableSection,
  type SortOrder,
} from '../utils/conversationState';
import { isPublicChannelKey } from '../utils/publicChannel';
import { getContactDisplayName } from '../utils/pubkey';
import { handleKeyboardActivate } from '../utils/a11y';
import { Input } from './ui/input';
import { Button } from './ui/button';
import { cn } from '@/lib/utils';
import { OthexSidebarNav } from '../othex/nav'; // Othex: section nav
// Othex: chat list rows, previews, drafts, row actions, recently deleted
import {
  ChatActionsSheet,
  ChatRow,
  type ChatActionHandlers,
  type ChatActionTarget,
} from '../othex/chat/ChatRow';
import { draftKey, useDraftPreviews } from '../othex/chat/drafts';
import { usePreviews } from '../othex/chat/previews';
import { RecentlyDeletedSheet } from '../othex/chat/RecentlyDeleted';
import { useSmallScreen } from '../othex/chat/smallScreen';

type FavoriteItem = { type: 'channel'; channel: Channel } | { type: 'contact'; contact: Contact };

// Grouping order for the Favorites "by type" sorts. Mirrors the standalone sidebar
// section order: Channels, Contacts (clients/sensors/unknown), Rooms, Repeaters.
function favoriteTypeRank(item: FavoriteItem): number {
  if (item.type === 'channel') return 0;
  switch (item.contact.type) {
    case CONTACT_TYPE_ROOM:
      return 2;
    case CONTACT_TYPE_REPEATER:
      return 3;
    default:
      return 1;
  }
}

// The next order when the section's sort toggle is clicked. Favorites cycles
// through all four orders; every other (single-type) section flips recent<->alpha.
function nextSortOrder(section: SidebarSortableSection, current: SortOrder): SortOrder {
  if (section === 'favorites') {
    const idx = FAVORITES_SORT_CYCLE.indexOf(current);
    return FAVORITES_SORT_CYCLE[(idx + 1) % FAVORITES_SORT_CYCLE.length];
  }
  return current === 'alpha' ? 'recent' : 'alpha';
}

// Compact glyph/text shown on the toggle for the current order.
function sortOrderLabel(order: SortOrder): string {
  switch (order) {
    case 'alpha':
      return 'A-Z';
    case 'type-recent':
      return 'Type ⏱';
    case 'type-alpha':
      return 'Type A-Z';
    case 'recent':
    default:
      return '⏱';
  }
}

// Human phrase for aria/title, describing what the order sorts by.
function sortOrderDescription(order: SortOrder): string {
  switch (order) {
    case 'alpha':
      return 'alphabetically';
    case 'type-recent':
      return 'by type, then recent';
    case 'type-alpha':
      return 'by type, then alphabetically';
    case 'recent':
    default:
      return 'by recent';
  }
}

type ConversationRow = {
  key: string;
  type: 'channel' | 'contact';
  id: string;
  name: string;
  unreadCount: number;
  isMention: boolean;
  notificationsEnabled: boolean;
  muted?: boolean;
  contact?: Contact;
  favorite: boolean;
  /** Last message time (seconds); 0 when none. */
  time: number;
};

// Othex: one section open at a time. The open section is kept by id; while
// searching every section shows its matches without changing what is kept.
type SectionId = 'favorites' | 'channels' | 'contacts' | 'repeaters' | 'rooms' | 'tools';
const SECTION_ORDER: SectionId[] = [
  'favorites',
  'channels',
  'contacts',
  'repeaters',
  'rooms',
  'tools',
];

const SIDEBAR_COLLAPSE_STATE_KEY = 'remoteterm-sidebar-collapse-state';
const SIDEBAR_OPEN_SECTION_KEY = 'othex-sidebar-open-section';

function isSectionId(v: unknown): v is SectionId {
  return typeof v === 'string' && (SECTION_ORDER as string[]).includes(v);
}

/** The kept open section; from the old per-section flags (first open one) once. */
function loadOpenSection(): SectionId | null {
  try {
    const raw = localStorage.getItem(SIDEBAR_OPEN_SECTION_KEY);
    if (raw !== null) return isSectionId(raw) ? raw : null;
    const legacy = localStorage.getItem(SIDEBAR_COLLAPSE_STATE_KEY);
    if (!legacy) return 'favorites';
    const parsed = JSON.parse(legacy) as Partial<Record<SectionId, boolean>>;
    return SECTION_ORDER.find((id) => parsed[id] === false) ?? null;
  } catch {
    return 'favorites';
  }
}

interface SidebarProps {
  contacts: Contact[];
  channels: Channel[];
  activeConversation: Conversation | null;
  onSelectConversation: (conversation: Conversation) => void;
  onNewMessage: (event?: React.MouseEvent<HTMLButtonElement>) => void;
  lastMessageTimes: ConversationTimes;
  unreadCounts: Record<string, number>;
  /** Tracks which conversations have unread messages that mention the user */
  mentions: Record<string, boolean>;
  showCracker: boolean;
  crackerRunning: boolean;
  onToggleCracker: () => void;
  onMarkAllRead: () => void;
  isConversationNotificationsEnabled?: (type: 'channel' | 'contact', id: string) => boolean;
  blockedKeys?: string[];
  blockedNames?: string[];
  /** Othex: long-press / right-click row actions (none: rows have no actions). */
  othexChatActions?: ChatActionHandlers;
}

function loadInitialSectionSortOrders(): SidebarSectionSortOrders {
  const storedOrders = loadLocalStorageSidebarSectionSortOrders();
  if (storedOrders) return storedOrders;

  const legacyOrder = loadLegacyLocalStorageSortOrder();
  const orders = buildSidebarSectionSortOrders(legacyOrder ?? undefined);
  saveLocalStorageSidebarSectionSortOrders(orders);
  return orders;
}

export function Sidebar({
  contacts,
  channels,
  activeConversation,
  onSelectConversation,
  onNewMessage,
  lastMessageTimes,
  unreadCounts,
  mentions,
  showCracker,
  crackerRunning,
  onToggleCracker,
  onMarkAllRead,
  isConversationNotificationsEnabled,
  blockedKeys = [],
  blockedNames = [],
  othexChatActions,
}: SidebarProps) {
  // Othex: chats first on small screens, previews and drafts on every row
  const small = useSmallScreen();
  const previews = usePreviews();
  const draftPreviews = useDraftPreviews();
  const [actionTarget, setActionTarget] = useState<ChatActionTarget | null>(null);
  const [deletedOpen, setDeletedOpen] = useState(false);
  // Othex: small screens fold Repeaters and Tools; at most one of them is open.
  const [smallOpen, setSmallOpen] = useState<'repeaters' | 'tools' | null>(null);
  const smallToolsOpen = smallOpen === 'tools';
  const smallRepeatersOpen = smallOpen === 'repeaters';

  const isContactBlocked = useCallback(
    (c: Contact) =>
      blockedKeys.includes(c.public_key.toLowerCase()) ||
      (c.name != null && blockedNames.includes(c.name)),
    [blockedKeys, blockedNames]
  );

  const [searchQuery, setSearchQuery] = useState('');
  const initialSectionSortOrders = useMemo(loadInitialSectionSortOrders, []);
  const [sectionSortOrders, setSectionSortOrders] = useState(initialSectionSortOrders);
  const [openSection, setOpenSection] = useState<SectionId | null>(loadOpenSection);

  const handleSortToggle = (section: SidebarSortableSection) => {
    setSectionSortOrders((prev) => {
      const nextOrder = nextSortOrder(section, prev[section]);
      const updated = { ...prev, [section]: nextOrder };
      saveLocalStorageSidebarSectionSortOrders(updated);
      return updated;
    });
  };

  const handleSelectConversation = (conversation: Conversation) => {
    setSearchQuery('');
    onSelectConversation(conversation);
  };

  const isActive = (
    type: 'contact' | 'channel' | 'raw' | 'map' | 'visualizer' | 'search' | 'trace',
    id: string
  ) => activeConversation?.type === type && activeConversation?.id === id;

  // Get unread count for a conversation
  const getUnreadCount = (type: 'channel' | 'contact', id: string): number => {
    const key = getStateKey(type, id);
    return unreadCounts[key] || 0;
  };

  // Check if a conversation has a mention
  const hasMention = (type: 'channel' | 'contact', id: string): boolean => {
    const key = getStateKey(type, id);
    return mentions[key] || false;
  };

  const getLastMessageTime = useCallback(
    (type: 'channel' | 'contact', id: string) => {
      const key = getStateKey(type, id);
      return lastMessageTimes[key] || 0;
    },
    [lastMessageTimes]
  );

  const getContactHeardTime = useCallback((contact: Contact): number => {
    // Prefer last_seen (server receive wall clock — the value the UI shows as
    // "Last heard") so the recency sort matches the displayed date. Fall back to
    // last_advert only for repeaters known purely from radio sync, which have no
    // independent last_seen. Using Math.max here let a radio-reported (sender
    // clock, skew-prone) last_advert pin a repeater to the top even when its
    // displayed last_seen was older. See ContactStatusInfo "Last heard".
    return contact.last_seen || contact.last_advert || 0;
  }, []);

  const getContactRecentTime = useCallback(
    (contact: Contact): number => {
      if (contact.type === CONTACT_TYPE_REPEATER) {
        return getContactHeardTime(contact);
      }
      return getLastMessageTime('contact', contact.public_key) || getContactHeardTime(contact);
    },
    [getContactHeardTime, getLastMessageTime]
  );

  // Deduplicate channels by key only.
  // Channel names are not unique; distinct keys must remain visible.
  const uniqueChannels = useMemo(
    () =>
      channels.reduce<Channel[]>((acc, channel) => {
        if (!acc.some((c) => c.key === channel.key)) {
          acc.push(channel);
        }
        return acc;
      }, []),
    [channels]
  );

  // Deduplicate contacts by public key, preferring ones with names
  // Also filter out any contacts with empty public keys
  const uniqueContacts = useMemo(
    () =>
      contacts
        .filter((c) => c.public_key && c.public_key.length > 0)
        .sort((a, b) => {
          // Sort contacts with names first
          if (a.name && !b.name) return -1;
          if (!a.name && b.name) return 1;
          return (a.name || '').localeCompare(b.name || '');
        })
        .reduce<Contact[]>((acc, contact) => {
          if (!acc.some((c) => c.public_key === contact.public_key)) {
            acc.push(contact);
          }
          return acc;
        }, []),
    [contacts]
  );

  // Sort channels based on sort order, with Public always first
  const sortedChannels = useMemo(
    () =>
      [...uniqueChannels].sort((a, b) => {
        // Public channel always sorts to the top
        if (isPublicChannelKey(a.key)) return -1;
        if (isPublicChannelKey(b.key)) return 1;

        // Muted channels always sort to the bottom
        if (a.muted && !b.muted) return 1;
        if (!a.muted && b.muted) return -1;

        if (sectionSortOrders.channels === 'recent') {
          const timeA = getLastMessageTime('channel', a.key);
          const timeB = getLastMessageTime('channel', b.key);
          if (timeA && timeB) return timeB - timeA;
          if (timeA && !timeB) return -1;
          if (!timeA && timeB) return 1;
        }
        return a.name.localeCompare(b.name);
      }),
    [uniqueChannels, sectionSortOrders.channels, getLastMessageTime]
  );

  const sortContactsByOrder = useCallback(
    (items: Contact[], order: SortOrder) =>
      [...items].sort((a, b) => {
        // Unread DM contacts always float to the top
        const unreadA = unreadCounts[getStateKey('contact', a.public_key)] || 0;
        const unreadB = unreadCounts[getStateKey('contact', b.public_key)] || 0;
        if (unreadA > 0 && unreadB === 0) return -1;
        if (unreadA === 0 && unreadB > 0) return 1;

        if (order === 'recent') {
          const timeA = getContactRecentTime(a);
          const timeB = getContactRecentTime(b);
          if (timeA && timeB) return timeB - timeA;
          if (timeA && !timeB) return -1;
          if (!timeA && timeB) return 1;
        }
        return (a.name || a.public_key).localeCompare(b.name || b.public_key);
      }),
    [getContactRecentTime, unreadCounts]
  );

  const sortRepeatersByOrder = useCallback(
    (items: Contact[], order: SortOrder) =>
      [...items].sort((a, b) => {
        if (order === 'recent') {
          const timeA = getContactHeardTime(a);
          const timeB = getContactHeardTime(b);
          if (timeA && timeB) return timeB - timeA;
          if (timeA && !timeB) return -1;
          if (!timeA && timeB) return 1;
        }
        return (a.name || a.public_key).localeCompare(b.name || b.public_key);
      }),
    [getContactHeardTime]
  );

  const getFavoriteItemName = useCallback(
    (item: FavoriteItem) =>
      item.type === 'channel'
        ? item.channel.name
        : getContactDisplayName(
            item.contact.name,
            item.contact.public_key,
            item.contact.last_advert
          ),
    []
  );

  const sortFavoriteItemsByOrder = useCallback(
    (items: FavoriteItem[], order: SortOrder) => {
      const typeGrouped = order === 'type-recent' || order === 'type-alpha';
      const byRecent = order === 'recent' || order === 'type-recent';
      return [...items].sort((a, b) => {
        if (typeGrouped) {
          const rankDiff = favoriteTypeRank(a) - favoriteTypeRank(b);
          if (rankDiff !== 0) return rankDiff;
        }

        if (byRecent) {
          const timeA =
            a.type === 'channel'
              ? getLastMessageTime('channel', a.channel.key)
              : getContactRecentTime(a.contact);
          const timeB =
            b.type === 'channel'
              ? getLastMessageTime('channel', b.channel.key)
              : getContactRecentTime(b.contact);
          if (timeA && timeB) return timeB - timeA;
          if (timeA && !timeB) return -1;
          if (!timeA && timeB) return 1;
        }

        return getFavoriteItemName(a).localeCompare(getFavoriteItemName(b));
      });
    },
    [getContactRecentTime, getFavoriteItemName, getLastMessageTime]
  );

  // Split non-repeater contacts and repeater contacts into separate sorted lists
  const sortedNonRepeaterContacts = useMemo(
    () =>
      sortContactsByOrder(
        uniqueContacts.filter(
          (c) => c.type !== CONTACT_TYPE_REPEATER && c.type !== CONTACT_TYPE_ROOM
        ),
        sectionSortOrders.contacts
      ),
    [uniqueContacts, sectionSortOrders.contacts, sortContactsByOrder]
  );

  const sortedRooms = useMemo(
    () =>
      sortContactsByOrder(
        uniqueContacts.filter((c) => c.type === CONTACT_TYPE_ROOM),
        sectionSortOrders.rooms
      ),
    [uniqueContacts, sectionSortOrders.rooms, sortContactsByOrder]
  );

  const sortedRepeaters = useMemo(
    () =>
      sortRepeatersByOrder(
        uniqueContacts.filter((c) => c.type === CONTACT_TYPE_REPEATER),
        sectionSortOrders.repeaters
      ),
    [uniqueContacts, sectionSortOrders.repeaters, sortRepeatersByOrder]
  );

  // Filter by search query
  const query = searchQuery.toLowerCase().trim();
  const isSearching = query.length > 0;

  const filteredChannels = useMemo(
    () =>
      query
        ? sortedChannels.filter(
            (c) => c.name.toLowerCase().includes(query) || c.key.toLowerCase().startsWith(query)
          )
        : sortedChannels,
    [sortedChannels, query]
  );

  const filteredNonRepeaterContacts = useMemo(() => {
    const visible = sortedNonRepeaterContacts.filter((c) => !isContactBlocked(c));
    return query
      ? visible.filter(
          (c) =>
            c.name?.toLowerCase().includes(query) || c.public_key.toLowerCase().startsWith(query)
        )
      : visible;
  }, [sortedNonRepeaterContacts, query, isContactBlocked]);

  const filteredRooms = useMemo(() => {
    const visible = sortedRooms.filter((c) => !isContactBlocked(c));
    return query
      ? visible.filter(
          (c) =>
            c.name?.toLowerCase().includes(query) || c.public_key.toLowerCase().startsWith(query)
        )
      : visible;
  }, [sortedRooms, query, isContactBlocked]);

  const filteredRepeaters = useMemo(() => {
    const visible = sortedRepeaters.filter((c) => !isContactBlocked(c));
    return query
      ? visible.filter(
          (c) =>
            c.name?.toLowerCase().includes(query) || c.public_key.toLowerCase().startsWith(query)
        )
      : visible;
  }, [sortedRepeaters, query, isContactBlocked]);

  useEffect(() => {
    try {
      localStorage.setItem(SIDEBAR_OPEN_SECTION_KEY, openSection ?? '');
    } catch {
      // Ignore localStorage write failures (e.g., disabled storage)
    }
  }, [openSection]);

  // Separate favorites from regular items, and build combined favorites list
  const {
    favoriteItems,
    nonFavoriteChannels,
    nonFavoriteContacts,
    nonFavoriteRooms,
    nonFavoriteRepeaters,
  } = useMemo(() => {
    const favChannels = filteredChannels.filter((c) => c.favorite);
    const favContacts = [
      ...filteredNonRepeaterContacts,
      ...filteredRooms,
      ...filteredRepeaters,
    ].filter((c) => c.favorite);
    const nonFavChannels = filteredChannels.filter((c) => !c.favorite);
    const nonFavContacts = filteredNonRepeaterContacts.filter((c) => !c.favorite);
    const nonFavRooms = filteredRooms.filter((c) => !c.favorite);
    const nonFavRepeaters = filteredRepeaters.filter((c) => !c.favorite);

    const items: FavoriteItem[] = [
      ...favChannels.map((channel) => ({ type: 'channel' as const, channel })),
      ...favContacts.map((contact) => ({ type: 'contact' as const, contact })),
    ];

    return {
      favoriteItems: sortFavoriteItemsByOrder(items, sectionSortOrders.favorites),
      nonFavoriteChannels: nonFavChannels,
      nonFavoriteContacts: nonFavContacts,
      nonFavoriteRooms: nonFavRooms,
      nonFavoriteRepeaters: nonFavRepeaters,
    };
  }, [
    filteredChannels,
    filteredNonRepeaterContacts,
    filteredRooms,
    filteredRepeaters,
    sectionSortOrders.favorites,
    sortFavoriteItemsByOrder,
  ]);

  const buildChannelRow = (channel: Channel, keyPrefix: string): ConversationRow => ({
    key: `${keyPrefix}-${channel.key}`,
    type: 'channel',
    id: channel.key,
    name: channel.name,
    unreadCount: channel.muted ? 0 : getUnreadCount('channel', channel.key),
    isMention: channel.muted ? false : hasMention('channel', channel.key),
    notificationsEnabled: isConversationNotificationsEnabled?.('channel', channel.key) ?? false,
    muted: channel.muted,
    favorite: channel.favorite,
    time: getLastMessageTime('channel', channel.key),
  });

  const buildContactRow = (contact: Contact, keyPrefix: string): ConversationRow => ({
    key: `${keyPrefix}-${contact.public_key}`,
    type: 'contact',
    id: contact.public_key,
    name: getContactDisplayName(contact.name, contact.public_key, contact.last_advert),
    unreadCount: getUnreadCount('contact', contact.public_key),
    isMention: hasMention('contact', contact.public_key),
    notificationsEnabled:
      isConversationNotificationsEnabled?.('contact', contact.public_key) ?? false,
    contact,
    favorite: contact.favorite,
    time: getLastMessageTime('contact', contact.public_key),
  });

  const renderConversationRow = (row: ConversationRow) => {
    const highlightUnread =
      row.isMention ||
      (row.type === 'contact' &&
        row.contact?.type !== CONTACT_TYPE_REPEATER &&
        row.unreadCount > 0);

    return (
      <ChatRow
        key={row.key}
        type={row.type}
        name={row.name}
        contact={row.contact}
        active={isActive(row.type, row.id)}
        unreadCount={row.unreadCount}
        highlightUnread={highlightUnread}
        isMention={row.isMention}
        notificationsEnabled={row.notificationsEnabled}
        muted={row.muted}
        time={row.time || null}
        preview={previews[getStateKey(row.type, row.id)]}
        draft={draftPreviews.get(draftKey(row.type, row.id)) ?? null}
        onSelect={() =>
          handleSelectConversation({
            type: row.type,
            id: row.id,
            name: row.name,
          })
        }
        onActions={
          othexChatActions
            ? () =>
                setActionTarget({
                  type: row.type,
                  id: row.id,
                  name: row.name,
                  favorite: row.favorite,
                  muted: row.muted ?? false,
                  unreadCount: row.unreadCount,
                  deletable: !(row.type === 'channel' && isPublicChannelKey(row.id)),
                })
            : undefined
        }
      />
    );
  };

  const renderSidebarActionRow = ({
    key,
    active = false,
    icon,
    label,
    onClick,
  }: {
    key: string;
    active?: boolean;
    icon: React.ReactNode;
    label: React.ReactNode;
    onClick: () => void;
  }) => (
    <div
      key={key}
      data-active={active ? 'true' : undefined}
      className={cn(
        'sidebar-action-row mx-1.5 flex min-h-[44px] cursor-pointer items-center gap-3 rounded-othex px-2.5 py-2 text-sm transition-colors hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        active && 'bg-surface-2'
      )}
      role="button"
      tabIndex={0}
      aria-current={active ? 'page' : undefined}
      onKeyDown={handleKeyboardActivate}
      onClick={onClick}
    >
      <span className="sidebar-tool-icon" aria-hidden="true">
        {icon}
      </span>
      <span className="sidebar-tool-label flex-1 truncate">{label}</span>
    </div>
  );

  const getSectionUnreadCount = (rows: ConversationRow[]): number =>
    rows.reduce((total, row) => total + row.unreadCount, 0);

  const sectionHasMention = (rows: ConversationRow[]): boolean => rows.some((row) => row.isMention);

  const favoriteRows = favoriteItems.map((item) =>
    item.type === 'channel'
      ? buildChannelRow(item.channel, 'fav-chan')
      : buildContactRow(item.contact, 'fav-contact')
  );
  const channelRows = nonFavoriteChannels.map((channel) => buildChannelRow(channel, 'chan'));
  const contactRows = nonFavoriteContacts.map((contact) => buildContactRow(contact, 'contact'));
  const roomRows = nonFavoriteRooms.map((contact) => buildContactRow(contact, 'room'));
  const repeaterRows = nonFavoriteRepeaters.map((contact) => buildContactRow(contact, 'repeater'));

  const favoritesUnreadCount = getSectionUnreadCount(favoriteRows);
  const channelsUnreadCount = getSectionUnreadCount(channelRows);
  const contactsUnreadCount = getSectionUnreadCount(contactRows);
  const roomsUnreadCount = getSectionUnreadCount(roomRows);
  const repeatersUnreadCount = getSectionUnreadCount(repeaterRows);
  const favoritesHasMention = sectionHasMention(favoriteRows);
  const channelsHasMention = sectionHasMention(channelRows);
  const toolRows = !query
    ? [
        renderSidebarActionRow({
          key: 'tool-raw',
          active: isActive('raw', 'raw'),
          icon: <Logs className="h-4 w-4" />,
          label: 'Packet Feed',
          onClick: () =>
            handleSelectConversation({
              type: 'raw',
              id: 'raw',
              name: 'Raw Packet Feed',
            }),
        }),
        renderSidebarActionRow({
          key: 'tool-map',
          active: isActive('map', 'map'),
          icon: <Map className="h-4 w-4" />,
          label: 'Node Map',
          onClick: () =>
            handleSelectConversation({
              type: 'map',
              id: 'map',
              name: 'Node Map',
            }),
        }),
        renderSidebarActionRow({
          key: 'tool-visualizer',
          active: isActive('visualizer', 'visualizer'),
          icon: <ChartNetwork className="h-4 w-4" />,
          label: 'Mesh Visualizer',
          onClick: () =>
            handleSelectConversation({
              type: 'visualizer',
              id: 'visualizer',
              name: 'Mesh Visualizer',
            }),
        }),
        renderSidebarActionRow({
          key: 'tool-trace',
          active: isActive('trace', 'trace'),
          icon: <Cable className="h-4 w-4" />,
          label: 'Trace',
          onClick: () =>
            handleSelectConversation({
              type: 'trace',
              id: 'trace',
              name: 'Trace',
            }),
        }),
        renderSidebarActionRow({
          key: 'tool-search',
          active: isActive('search', 'search'),
          icon: <SearchIcon className="h-4 w-4" />,
          label: 'Message Search',
          onClick: () =>
            handleSelectConversation({
              type: 'search',
              id: 'search',
              name: 'Message Search',
            }),
        }),
        renderSidebarActionRow({
          key: 'tool-cracker',
          active: showCracker,
          icon: <LockOpen className="h-4 w-4" />,
          label: (
            <>
              {showCracker ? 'Hide' : 'Show'} Channel Finder
              <span
                className={cn(
                  'ml-1 text-[0.6875rem]',
                  crackerRunning ? 'text-primary' : 'text-muted-foreground'
                )}
              >
                ({crackerRunning ? 'running' : 'idle'})
              </span>
            </>
          ),
          onClick: onToggleCracker,
        }),
        renderSidebarActionRow({
          key: 'tool-deleted',
          active: deletedOpen,
          icon: <Trash2 className="h-4 w-4" />,
          label: 'Recently deleted',
          onClick: () => setDeletedOpen(true),
        }),
      ]
    : [];

  const renderSectionHeader = (
    title: string,
    collapsed: boolean,
    onToggle: () => void,
    sortSection: SidebarSortableSection | null = null,
    unreadCount = 0,
    highlightUnread = false
  ) => {
    const effectiveCollapsed = isSearching ? false : collapsed;
    const sectionSortOrder = sortSection ? sectionSortOrders[sortSection] : null;

    return (
      <div className="flex min-h-[44px] items-center justify-between px-3 pt-1.5">
        <button
          className={cn(
            'flex min-h-[44px] items-center gap-1.5 rounded text-[0.8125rem] text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
            isSearching && 'cursor-default'
          )}
          aria-expanded={!effectiveCollapsed}
          onClick={() => {
            if (!isSearching) onToggle();
          }}
          title={effectiveCollapsed ? `Expand ${title}` : `Collapse ${title}`}
        >
          {effectiveCollapsed ? (
            <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
          ) : (
            <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
          )}
          <span>{title}</span>
        </button>
        {(sortSection || unreadCount > 0) && (
          <div className="ml-auto flex items-center gap-1.5">
            {sortSection && sectionSortOrder && (
              <button
                className="min-h-[44px] whitespace-nowrap rounded bg-transparent px-2 text-xs text-muted-foreground/70 transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => handleSortToggle(sortSection)}
                aria-label={`Sort ${title} ${sortOrderDescription(
                  nextSortOrder(sortSection, sectionSortOrder)
                )}`}
                title={`Currently sorted ${sortOrderDescription(
                  sectionSortOrder
                )}. Click to sort ${sortOrderDescription(
                  nextSortOrder(sortSection, sectionSortOrder)
                )}.`}
              >
                {sortOrderLabel(sectionSortOrder)}
              </button>
            )}
            {unreadCount > 0 && (
              <span
                className={cn(
                  'rounded-full px-1.5 py-0.5 text-xs',
                  highlightUnread
                    ? 'bg-badge-mention text-badge-mention-foreground'
                    : 'bg-surface-2 text-muted-foreground'
                )}
                aria-label={`${unreadCount} unread`}
              >
                {unreadCount}
              </span>
            )}
          </div>
        )}
      </div>
    );
  };

  // Othex: small screens put chats first. Unread on top, then Favorites, then
  // Recent (every channel, contact and room by last activity); repeaters and
  // tools follow, folded.
  const rowRecency = (row: ConversationRow): number =>
    row.type === 'contact' && row.contact ? getContactRecentTime(row.contact) : row.time;
  const byRecency = (a: ConversationRow, b: ConversationRow) => rowRecency(b) - rowRecency(a);
  const smallUnreadRows = small
    ? [...favoriteRows, ...channelRows, ...contactRows, ...roomRows]
        .filter((row) => row.unreadCount > 0)
        .sort(byRecency)
    : [];
  const smallFavoriteRows = small ? favoriteRows.filter((row) => row.unreadCount === 0) : [];
  const smallRecentRows = small
    ? [...channelRows, ...contactRows, ...roomRows]
        .filter((row) => row.unreadCount === 0)
        .sort(byRecency)
    : [];

  const renderListHeading = (title: string) => (
    <div role="heading" aria-level={3} className="px-4 pb-1 pt-4 text-[0.8125rem] text-faint">
      {title}
    </div>
  );

  const markAllReadRow =
    !query && Object.values(unreadCounts).some((c) => c > 0)
      ? renderSidebarActionRow({
          key: 'mark-all-read',
          icon: <CheckCheck className="h-4 w-4" />,
          label: <span className="text-muted-foreground">Mark all as read</span>,
          onClick: onMarkAllRead,
        })
      : null;

  const isEmpty =
    nonFavoriteContacts.length === 0 &&
    nonFavoriteRooms.length === 0 &&
    nonFavoriteChannels.length === 0 &&
    nonFavoriteRepeaters.length === 0 &&
    favoriteItems.length === 0;

  const smallList = (
    <>
      {markAllReadRow}
      {smallUnreadRows.length > 0 && (
        <>
          {renderListHeading('Unread')}
          {smallUnreadRows.map((row) => renderConversationRow(row))}
        </>
      )}
      {smallFavoriteRows.length > 0 && (
        <>
          {renderListHeading('Favorites')}
          {smallFavoriteRows.map((row) => renderConversationRow(row))}
        </>
      )}
      {smallRecentRows.length > 0 && (
        <>
          {renderListHeading('Recent')}
          {smallRecentRows.map((row) => renderConversationRow(row))}
        </>
      )}
      {nonFavoriteRepeaters.length > 0 && (
        <>
          {renderSectionHeader(
            'Repeaters',
            !smallRepeatersOpen,
            () => setSmallOpen((v) => (v === 'repeaters' ? null : 'repeaters')),
            'repeaters',
            repeatersUnreadCount
          )}
          {(isSearching || smallRepeatersOpen) &&
            repeaterRows.map((row) => renderConversationRow(row))}
        </>
      )}
      {toolRows.length > 0 && (
        <>
          {renderSectionHeader('Tools', !smallToolsOpen, () =>
            setSmallOpen((v) => (v === 'tools' ? null : 'tools'))
          )}
          {smallToolsOpen && toolRows}
        </>
      )}
    </>
  );

  // Othex: the kept section, or the first one that has rows when it has none.
  const presentSections: Record<SectionId, boolean> = {
    favorites: favoriteItems.length > 0,
    channels: nonFavoriteChannels.length > 0,
    contacts: nonFavoriteContacts.length > 0,
    repeaters: nonFavoriteRepeaters.length > 0,
    rooms: nonFavoriteRooms.length > 0,
    tools: toolRows.length > 0,
  };
  const shownSection: SectionId | null =
    openSection === null || presentSections[openSection]
      ? openSection
      : (SECTION_ORDER.find((id) => presentSections[id]) ?? null);
  const toggleSection = (id: SectionId) => setOpenSection(shownSection === id ? null : id);
  const favoritesCollapsed = shownSection !== 'favorites';
  const channelsCollapsed = shownSection !== 'channels';
  const contactsCollapsed = shownSection !== 'contacts';
  const repeatersCollapsed = shownSection !== 'repeaters';
  const roomsCollapsed = shownSection !== 'rooms';
  const toolsCollapsed = shownSection !== 'tools';

  const wideList = (
    <>
      {markAllReadRow}

      {/* Favorites */}
      {favoriteItems.length > 0 && (
        <>
          {renderSectionHeader(
            'Favorites',
            favoritesCollapsed,
            () => toggleSection('favorites'),
            'favorites',
            favoritesUnreadCount,
            favoritesHasMention
          )}
          {(isSearching || !favoritesCollapsed) &&
            favoriteRows.map((row) => renderConversationRow(row))}
        </>
      )}

      {/* Channels */}
      {nonFavoriteChannels.length > 0 && (
        <>
          {renderSectionHeader(
            'Channels',
            channelsCollapsed,
            () => toggleSection('channels'),
            'channels',
            channelsUnreadCount,
            channelsHasMention
          )}
          {(isSearching || !channelsCollapsed) &&
            channelRows.map((row) => renderConversationRow(row))}
        </>
      )}

      {/* Contacts */}
      {nonFavoriteContacts.length > 0 && (
        <>
          {renderSectionHeader(
            'Contacts',
            contactsCollapsed,
            () => toggleSection('contacts'),
            'contacts',
            contactsUnreadCount,
            contactsUnreadCount > 0
          )}
          {(isSearching || !contactsCollapsed) &&
            contactRows.map((row) => renderConversationRow(row))}
        </>
      )}

      {/* Repeaters */}
      {nonFavoriteRepeaters.length > 0 && (
        <>
          {renderSectionHeader(
            'Repeaters',
            repeatersCollapsed,
            () => toggleSection('repeaters'),
            'repeaters',
            repeatersUnreadCount
          )}
          {(isSearching || !repeatersCollapsed) &&
            repeaterRows.map((row) => renderConversationRow(row))}
        </>
      )}

      {/* Room Servers */}
      {nonFavoriteRooms.length > 0 && (
        <>
          {renderSectionHeader(
            'Room Servers',
            roomsCollapsed,
            () => toggleSection('rooms'),
            'rooms',
            roomsUnreadCount,
            roomsUnreadCount > 0
          )}
          {(isSearching || !roomsCollapsed) && roomRows.map((row) => renderConversationRow(row))}
        </>
      )}

      {/* Othex: Tools after the chats, as on small screens */}
      {toolRows.length > 0 && (
        <>
          {renderSectionHeader('Tools', toolsCollapsed, () => toggleSection('tools'))}
          {(isSearching || !toolsCollapsed) && toolRows}
        </>
      )}
    </>
  );

  return (
    <nav
      className="sidebar flex h-full min-h-0 w-full flex-col overflow-hidden bg-card md:w-64"
      aria-label="Conversations"
    >
      {/* Header: new conversation, and search inside messages */}
      <div className="flex items-center gap-2 px-3 pb-1 pt-3">
        <Button
          onClick={onNewMessage}
          title="New conversation"
          aria-label="New conversation"
          className="h-11 flex-1 justify-start gap-2 rounded-othex bg-[hsl(var(--othex-button))] px-3 text-sm font-normal text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))]"
        >
          <SquarePen className="h-4 w-4" />
          <span>New conversation</span>
        </Button>
        <button
          type="button"
          onClick={() =>
            handleSelectConversation({ type: 'search', id: 'search', name: 'Message Search' })
          }
          title="Search messages"
          aria-label="Search messages"
          aria-current={isActive('search', 'search') ? 'page' : undefined}
          className={cn(
            'flex h-11 w-11 flex-shrink-0 items-center justify-center rounded-othex text-muted-foreground transition-colors hover:bg-surface-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
            isActive('search', 'search') && 'bg-surface-2 text-foreground'
          )}
        >
          <SearchIcon className="h-5 w-5" />
        </button>
      </div>

      {/* List */}
      <div className="flex-1 min-h-0 overflow-y-auto pb-3 [contain:layout_paint]">
        <OthexSidebarNav activeConversation={activeConversation} /* Othex */ />
        <div className="px-3 py-2">
          <div className="relative min-w-0">
            <Input
              type="text"
              placeholder="Find a chat"
              aria-label="Search conversations"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              className={cn(
                'h-11 rounded-othex border-0 bg-surface-2 text-base md:h-9 md:text-sm',
                searchQuery ? 'pr-11' : 'pr-3'
              )}
            />
            {searchQuery && (
              <button
                className="absolute right-0 top-1/2 flex h-11 w-11 -translate-y-1/2 items-center justify-center rounded text-muted-foreground transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => setSearchQuery('')}
                title="Clear search"
                aria-label="Clear search"
              >
                <X className="h-4 w-4" />
              </button>
            )}
          </div>
        </div>

        {small ? smallList : wideList}

        {/* Empty state */}
        {isEmpty && (
          <div className="p-5 text-center text-sm text-muted-foreground">
            {query ? 'No matches found' : 'No conversations yet'}
          </div>
        )}
      </div>

      {othexChatActions && (
        <ChatActionsSheet
          target={actionTarget}
          actions={othexChatActions}
          onClose={() => setActionTarget(null)}
        />
      )}
      <RecentlyDeletedSheet
        open={deletedOpen}
        onOpenChange={setDeletedOpen}
        channels={channels}
        contacts={contacts}
      />
    </nav>
  );
}

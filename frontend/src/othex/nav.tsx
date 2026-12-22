import {
  Component,
  createContext,
  lazy,
  Suspense,
  useCallback,
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useState,
  type ComponentType,
  type ComponentProps,
  type LazyExoticComponent,
  type ReactNode,
} from 'react';
import {
  Activity,
  Antenna,
  Bot,
  Cable,
  ChartNetwork,
  ChevronDown,
  Download,
  LayoutGrid,
  Heart,
  LockOpen,
  LogOut,
  Map as MapIcon,
  MessageSquare,
  Ellipsis,
  RadioTower,
  Rows3,
  Search as SearchIcon,
  Settings,
  Trash2,
  Users,
  type LucideIcon,
} from 'lucide-react';

import type { Conversation } from '../types';
import type { Sidebar } from '../components/Sidebar';
import type { StatusBar } from '../components/StatusBar';
import type { SettingsModalProps } from '../components/SettingsModal';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '../components/ui/sheet';
import { toast } from '../components/ui/sonner';
import { getConversationHash } from '../utils/urlHash';
import { findPublicChannel } from '../utils/publicChannel';
import { cn } from '@/lib/utils';
import {
  afterSettingsClose,
  getOthexRoute,
  installHistoryBridge,
  leaveOthexPage,
  openOthexPage,
  useOthexRoute,
  type OthexPageId,
  type OthexRoute,
} from './navStore';
import { navigateFromLayer } from './backClose';
import { loginEnabled, signOut } from './session';
import { useCapabilities } from './capabilities';
import { promptInstall, useCanInstall } from './installPrompt';
import { PageSkeleton } from './ui';
import { RecentlyDeletedSheet } from './chat/RecentlyDeleted';

export type OthexNavId =
  | 'chats'
  | 'network'
  | 'map'
  | 'packets'
  | 'nodes'
  | 'radio'
  | 'radios'
  | 'bot'
  | 'settings'
  | 'credits';

export interface OthexNavItem {
  id: OthexNavId;
  label: string;
  icon: LucideIcon;
  hint: string;
  /** Shorter label for the narrow sidebar grid, shown under its group title. */
  short?: string;
}

export const OTHEX_NAV_ITEMS: OthexNavItem[] = [
  { id: 'chats', label: 'Chats', icon: MessageSquare, hint: 'Channels and direct messages' },
  { id: 'map', label: 'Map', icon: MapIcon, hint: 'Nodes, repeaters and links' },
  { id: 'packets', label: 'Packets', icon: Rows3, hint: 'Live packet feed with filters' },
  { id: 'nodes', label: 'Nodes', icon: Users, hint: 'Every node heard' },
  {
    id: 'radio',
    label: 'Radio controls',
    short: 'Controls',
    icon: RadioTower,
    hint: 'Settings that live on the radio',
  },
  {
    id: 'radios',
    label: 'My radios',
    short: 'Radios',
    icon: Antenna,
    hint: 'Several radios at once',
  },
  {
    id: 'network',
    label: 'Network',
    icon: Activity,
    hint: 'Radio health, traffic, who hears whom',
  },
  { id: 'bot', label: 'Bot', icon: Bot, hint: 'Bot command center' },
  { id: 'settings', label: 'Settings', icon: Settings, hint: 'App settings' },
  { id: 'credits', label: 'Credits', icon: Heart, hint: 'Projects Othex Mesh builds on' },
];

/** The four big mobile tabs; everything else lives under More. */
export const OTHEX_MOBILE_PRIMARY: OthexNavId[] = ['chats', 'map', 'packets', 'nodes'];

export type OthexNavGroupId = 'main' | 'radio' | 'look' | 'tools' | 'app';

export interface OthexNavGroup {
  id: OthexNavGroupId;
  title: string;
  ids: OthexNavId[];
}

/**
 * The one ordered list behind the sidebar Sections block and the phone More
 * sheet: the four main places, then Radio, Look around, Tools and App. Sign out
 * always comes last, on its own. Tools are views, not sections (OTHEX_TOOLS):
 * More lists them in this slot; the sidebar keeps them in its own Tools list
 * under the chats.
 */
export const OTHEX_NAV_GROUPS: OthexNavGroup[] = [
  { id: 'main', title: 'Main', ids: OTHEX_MOBILE_PRIMARY },
  { id: 'radio', title: 'Radio', ids: ['radio', 'radios'] },
  { id: 'look', title: 'Look around', ids: ['network', 'bot'] },
  { id: 'tools', title: 'Tools', ids: [] },
  { id: 'app', title: 'App', ids: ['settings', 'credits'] },
];

function groupItems(group: OthexNavGroup): OthexNavItem[] {
  return group.ids
    .map((id) => OTHEX_NAV_ITEMS.find((item) => item.id === id))
    .filter((item): item is OthexNavItem => !!item);
}

export type OthexToolId = 'visualizer' | 'trace' | 'search' | 'cracker' | 'deleted';

export interface OthexTool {
  id: OthexToolId;
  label: string;
  icon: LucideIcon;
  hint: string;
  /** One-word name for the More sheet's two columns (the full name stays the button's name). */
  short?: string;
}

/**
 * The sidebar's Tools, for the phone More sheet. The sidebar shows the full names;
 * More shows the short ones so nothing is cut off at 320 px.
 */
export const OTHEX_TOOLS: OthexTool[] = [
  {
    id: 'visualizer',
    label: 'Mesh visualizer',
    short: 'Visualizer',
    icon: ChartNetwork,
    hint: 'Packets moving across the mesh',
  },
  { id: 'trace', label: 'Trace', icon: Cable, hint: 'Trace a route through repeaters' },
  {
    id: 'search',
    label: 'Message Search',
    short: 'Search',
    icon: SearchIcon,
    hint: 'Search every message',
  },
  {
    id: 'cracker',
    label: 'Channel Finder',
    short: 'Finder',
    icon: LockOpen,
    hint: 'Find keys for unknown channels',
  },
  {
    id: 'deleted',
    label: 'Recently deleted',
    short: 'Deleted',
    icon: Trash2,
    hint: 'Restore deleted chats',
  },
];

/** Conversation-backed tools; the names are the saved conversation names, never shown. */
const TOOL_CONVERSATIONS: Partial<Record<OthexToolId, Conversation>> = {
  visualizer: { type: 'visualizer', id: 'visualizer', name: 'Mesh Visualizer' },
  trace: { type: 'trace', id: 'trace', name: 'Trace' },
  search: { type: 'search', id: 'search', name: 'Message Search' },
};

const PAGE_FOR_NAV: Partial<Record<OthexNavId, OthexPageId>> = {
  network: 'network',
  nodes: 'nodes',
  radio: 'radio',
  radios: 'radios',
  bot: 'bot',
  credits: 'credits',
};

const MAP_CONVERSATION: Conversation = { type: 'map', id: 'map', name: 'Node Map' };
const RAW_CONVERSATION: Conversation = { type: 'raw', id: 'raw', name: 'Raw Packet Feed' };

export function activeOthexNav(
  route: OthexRoute | null,
  activeConversation: Conversation | null | undefined,
  showSettings: boolean
): OthexNavId | null {
  if (showSettings) return 'settings';
  if (route) return route.page === 'node' ? 'nodes' : (route.page as OthexNavId);
  switch (activeConversation?.type) {
    case 'channel':
    case 'contact':
      return 'chats';
    case 'map':
      return 'map';
    case 'raw':
      return 'packets';
    default:
      return null;
  }
}

// ----------------------------------------------------------------- shell bridge

type SidebarProps = ComponentProps<typeof Sidebar>;

export interface OthexShell {
  sidebarProps: SidebarProps;
  statusProps: Pick<ComponentProps<typeof StatusBar>, 'health' | 'config'>;
  settingsProps: Omit<
    SettingsModalProps,
    'open' | 'pageMode' | 'externalSidebarNav' | 'desktopSection' | 'onClose' | 'onLocalLabelChange'
  >;
  showSettings: boolean;
  onToggleSettingsView: () => void;
  onCloseSettingsView: () => void;
  onSidebarOpenChange: (open: boolean) => void;
  activeConversation: Conversation | null;
}

let shellRef: OthexShell | null = null;
let lastChat: Conversation | null = null;

export function getOthexShell(): OthexShell | null {
  return shellRef;
}

const OthexShellContext = createContext<OthexShell | null>(null);

/** Live AppShell props for Othex pages (contacts, channels, health, radio settings). */
export function useOthexShellContext(): OthexShell | null {
  return useContext(OthexShellContext);
}

/** The shell for everything in the main pane: core views (packet details' Open chat) too. */
export function OthexShellProvider({
  shell,
  children,
}: {
  shell: OthexShell;
  children: ReactNode;
}) {
  return <OthexShellContext.Provider value={shell}>{children}</OthexShellContext.Provider>;
}

/** Go to a conversation-backed view or an Othex page. */
export function navigateOthex(id: OthexNavId, shell: OthexShell | null = shellRef): void {
  if (!shell) return;
  const page = PAGE_FOR_NAV[id];

  const go = () => {
    // The menu sheet (small screens) closes on every pick.
    shell.onSidebarOpenChange(false);
    if (id === 'settings') {
      leaveOthexPage();
      if (!shell.showSettings) shell.onToggleSettingsView();
      return;
    }
    if (page) {
      openOthexPage({ page });
      return;
    }
    let conv: Conversation | null = null;
    if (id === 'map') conv = MAP_CONVERSATION;
    else if (id === 'packets') conv = RAW_CONVERSATION;
    else if (id === 'chats') {
      const active = shell.activeConversation;
      if (active && (active.type === 'channel' || active.type === 'contact')) conv = active;
      else if (lastChat) conv = lastChat;
      else {
        const pub = findPublicChannel(shell.sidebarProps.channels);
        if (pub) conv = { type: 'channel', id: pub.key, name: pub.name };
      }
    }
    if (!conv) return;
    leaveOthexPage(getConversationHash(conv));
    shell.sidebarProps.onSelectConversation(conv);
  };

  if (id !== 'settings' && shell.showSettings) {
    afterSettingsClose(shell.onCloseSettingsView, go);
  } else {
    go();
  }
}

/** Radio controls of one radio, closing Settings first: it lies over every page. */
export function openRadioControls(id: number): void {
  const shell = shellRef;
  const go = () => {
    shell?.onSidebarOpenChange(false);
    openOthexPage({ page: 'radio', arg: String(id) });
  };
  if (shell?.showSettings) afterSettingsClose(shell.onCloseSettingsView, go);
  else go();
}

/** Open a conversation-backed view (map, packets, a tool), closing Settings first. */
export function openConversationView(
  conv: Conversation,
  shell: OthexShell | null = shellRef
): void {
  if (!shell) return;
  const go = () => {
    shell.onSidebarOpenChange(false);
    leaveOthexPage(getConversationHash(conv));
    shell.sidebarProps.onSelectConversation(conv);
  };
  if (shell.showSettings) afterSettingsClose(shell.onCloseSettingsView, go);
  else go();
}

/** Open a node's page. */
export function openNodePage(publicKey: string): void {
  openOthexPage({ page: 'node', arg: publicKey.toLowerCase() });
}

/** Show a node on the core map, centered on it. */
export function openMapFocus(publicKey: string): void {
  const shell = shellRef;
  if (!shell) return;
  const conv: Conversation = { ...MAP_CONVERSATION, mapFocusKey: publicKey };
  leaveOthexPage(`#map/focus/${encodeURIComponent(publicKey)}`);
  shell.sidebarProps.onSelectConversation(conv);
}

/**
 * AppShell hook. Keeps the shell bridge current, and wraps conversation picks
 * so choosing a chat (even the one already open) closes the Othex page.
 */
export function useOthexShell(shell: OthexShell) {
  installHistoryBridge();
  const route = useOthexRoute();

  useLayoutEffect(() => {
    shellRef = shell;
    const active = shell.activeConversation;
    if (active && (active.type === 'channel' || active.type === 'contact')) lastChat = active;
  });

  const coreSelect = shell.sidebarProps.onSelectConversation;
  const onSelectConversation = useCallback(
    (conv: Conversation) => {
      if (getOthexRoute()) leaveOthexPage(getConversationHash(conv));
      coreSelect(conv);
    },
    [coreSelect]
  );
  const sidebarProps = useMemo(
    () => ({ ...shell.sidebarProps, onSelectConversation }),
    [shell.sidebarProps, onSelectConversation]
  );

  return { route, sidebarProps, shell };
}

// ------------------------------------------------------------------ nav lists

const SIGN_OUT_ITEM: Pick<OthexNavItem, 'label' | 'icon' | 'hint'> = {
  label: 'Sign out',
  icon: LogOut,
  hint: 'Sign out of Othex Mesh on this device',
};

/** True once the server says password login is on; only then is there a Sign out. */
function useLoginEnabled(): boolean {
  const [enabled, setEnabled] = useState(false);
  useEffect(() => {
    let live = true;
    void loginEnabled().then((on) => {
      if (live) setEnabled(on);
    });
    return () => {
      live = false;
    };
  }, []);
  return enabled;
}

async function signOutOrSay(): Promise<void> {
  if (!(await signOut())) {
    toast.error('Could not reach the server', {
      description: 'You are still signed in. Try again in a moment.',
    });
  }
}

function NavButton({
  item,
  active,
  onClick,
  className,
  compact = false,
  pressed,
}: {
  item: Pick<OthexNavItem, 'label' | 'icon' | 'hint' | 'short'>;
  active: boolean;
  onClick: () => void;
  className?: string;
  /** Show the short label (the full one stays the button's name). */
  compact?: boolean;
  /** For an on/off tool (Channel Finder). */
  pressed?: boolean;
}) {
  const Icon = item.icon;
  const shown = compact && item.short ? item.short : item.label;
  return (
    <button
      type="button"
      onClick={onClick}
      aria-current={active ? 'page' : undefined}
      aria-pressed={pressed}
      aria-label={shown === item.label ? undefined : item.label}
      title={item.hint}
      className={cn(
        'flex items-center gap-3 rounded-md px-3 min-h-[44px] text-left text-[0.875rem] font-normal transition-colors',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
        active ? 'bg-accent text-foreground' : 'text-muted-foreground hover:bg-accent/60',
        className
      )}
    >
      <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
      <span className="truncate">{shown}</span>
    </button>
  );
}

/** Remembers whether the desktop sidebar shows the full section list. */
export const SIDEBAR_SECTIONS_OPEN_KEY = 'othex-sidebar-sections-open';

function readSectionsOpen(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_SECTIONS_OPEN_KEY) === '1';
  } catch {
    return false;
  }
}

function writeSectionsOpen(open: boolean): void {
  try {
    window.localStorage.setItem(SIDEBAR_SECTIONS_OPEN_KEY, open ? '1' : '0');
  } catch {
    // private mode or storage full: it just won't be remembered
  }
}

/**
 * Sidebar section: the Othex sections above the core app's conversation list.
 * Folded to one row by default so the chats get the height; the choice is
 * remembered on this device.
 */
export function OthexSidebarNav({
  activeConversation,
}: {
  activeConversation: Conversation | null;
}) {
  const route = useOthexRoute();
  const active = activeOthexNav(route, activeConversation, false);
  const canSignOut = useLoginEnabled();
  const uid = useId();
  const [open, setOpen] = useState(readSectionsOpen);
  const toggle = () => {
    setOpen((was) => {
      writeSectionsOpen(!was);
      return !was;
    });
  };
  const activeLabel = OTHEX_NAV_ITEMS.find((i) => i.id === active)?.label ?? null;
  // From the menu sheet: the page takes over the sheet's history entry, and the sheet closes.
  const go = (id: OthexNavId) => navigateFromLayer(() => navigateOthex(id));
  const button = (item: OthexNavItem) => (
    <NavButton
      key={item.id}
      item={item}
      active={active === item.id}
      onClick={() => go(item.id)}
      compact
    />
  );
  return (
    // Othex: the same block on every screen size (in the menu sheet on small screens),
    // in the same groups and order as the More sheet. The two radio pages sit under a
    // Radio title with short labels, so nothing is cut off.
    <div className="px-2 pt-2 pb-1" aria-label="Othex sections" role="group">
      <button
        type="button"
        aria-expanded={open}
        aria-controls="othex-sidebar-sections"
        onClick={toggle}
        className="flex min-h-[44px] w-full items-center gap-3 rounded-md px-3 text-left text-[0.875rem] font-normal text-muted-foreground hover:bg-accent/60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <LayoutGrid className="h-4 w-4 shrink-0" aria-hidden="true" />
        <span className="flex-1">Sections</span>
        {!open && activeLabel ? (
          <span className="truncate text-xs" data-testid="sections-current">
            {activeLabel}
          </span>
        ) : null}
        <ChevronDown
          aria-hidden="true"
          className={cn(
            'h-4 w-4 shrink-0 transition-transform motion-reduce:transition-none',
            open && 'rotate-180'
          )}
        />
      </button>
      {open ? (
        <div id="othex-sidebar-sections" className="space-y-2 pt-1 pb-2">
          {OTHEX_NAV_GROUPS.filter((g) => g.ids.length > 0).map((group) =>
            group.id === 'main' ? (
              <div key={group.id} className="grid grid-cols-2 gap-1">
                {groupItems(group).map(button)}
              </div>
            ) : (
              <div key={group.id} role="group" aria-labelledby={`${uid}-${group.id}`}>
                {/* A plain label, not a heading: the sidebar's own headings start below. */}
                <p
                  id={`${uid}-${group.id}`}
                  className="px-3 pb-1 text-xs font-normal text-muted-foreground"
                >
                  {group.title}
                </p>
                <div className="grid grid-cols-2 gap-1">{groupItems(group).map(button)}</div>
              </div>
            )
          )}
          {canSignOut && (
            <div className="pt-1">
              <NavButton
                item={SIGN_OUT_ITEM}
                active={false}
                onClick={() => void signOutOrSay()}
                className="w-full"
              />
            </div>
          )}
        </div>
      ) : null}
    </div>
  );
}

function ago(ms: number, now: number): string {
  const s = Math.max(0, Math.round((now - ms) / 1000));
  if (s < 60) return 'just now';
  const m = Math.round(s / 60);
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 48) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}

/** One quiet line: radio, server and the last packet heard. */
export function MoreStatusLine({ radioConnected }: { radioConnected: boolean | null }) {
  const caps = useCapabilities();
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = window.setInterval(() => setNow(Date.now()), 30_000);
    return () => window.clearInterval(t);
  }, []);
  const radio =
    radioConnected === null ? 'Radio unknown' : radioConnected ? 'Radio connected' : 'Radio off';
  const server = caps.serverReachable ? 'Server reachable' : 'Server not reachable';
  const packet = caps.lastPacket ? `Last packet ${ago(caps.lastPacket, now)}` : 'No packets yet';
  return (
    <p className="text-sm text-muted-foreground" data-testid="more-status">
      {radio} · {server} · {packet}
    </p>
  );
}

/**
 * Below 768px, and on short landscape screens up to 1023px: five tabs at the
 * bottom; More opens the rest.
 */
export function OthexMobileNav({ shell, route }: { shell: OthexShell; route: OthexRoute | null }) {
  const [moreOpen, setMoreOpen] = useState(false);
  const [deletedOpen, setDeletedOpen] = useState(false);
  const active = activeOthexNav(route, shell.activeConversation, shell.showSettings);
  const primary = groupItems(OTHEX_NAV_GROUPS[0]);
  const activeType = route || shell.showSettings ? null : shell.activeConversation?.type;
  const activeTool: OthexToolId | null =
    OTHEX_TOOLS.find((t) => activeType && TOOL_CONVERSATIONS[t.id]?.type === activeType)?.id ??
    null;
  const moreActive =
    (active !== null && !OTHEX_MOBILE_PRIMARY.includes(active)) || activeTool !== null;
  const canSignOut = useLoginEnabled();
  const canInstall = useCanInstall();
  const { showCracker, onToggleCracker, channels, contacts } = shell.sidebarProps;

  const go = (id: OthexNavId) => {
    setMoreOpen(false);
    // The page replaces the sheet's history entry: Back returns to where More was opened.
    navigateFromLayer(() => navigateOthex(id, shell));
  };

  const pickTool = (id: OthexToolId) => {
    if (id === 'deleted') {
      // Opens on top of More, as it does on top of the sidebar; closing it returns here.
      setDeletedOpen(true);
      return;
    }
    setMoreOpen(false);
    if (id === 'cracker') {
      onToggleCracker?.();
      return;
    }
    const conv = TOOL_CONVERSATIONS[id];
    if (conv) navigateFromLayer(() => openConversationView(conv, shell));
  };

  const moreRow = 'min-h-[48px] bg-secondary';

  // On a short screen (landscape) the tabs are 44px, icon beside the label.
  const tabClass = (on: boolean) =>
    cn(
      'relative flex flex-1 flex-col items-center justify-center gap-1 min-h-[56px] text-[0.75rem] font-normal',
      '[@media(max-height:499px)]:min-h-[44px] [@media(max-height:499px)]:flex-row [@media(max-height:499px)]:gap-2',
      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset',
      on ? 'text-primary' : 'text-muted-foreground'
    );

  // Othex: a short bar marks the active tab (not color alone)
  const indicator = (on: boolean) =>
    on ? (
      <span
        aria-hidden="true"
        data-testid="tab-indicator"
        className="absolute top-0 left-1/2 h-[3px] w-8 -translate-x-1/2 rounded-b-full bg-primary"
      />
    ) : null;

  return (
    <>
      <nav
        className="md:hidden [@media(max-width:1023px)_and_(max-height:499px)]:flex flex shrink-0 bg-card pb-[env(safe-area-inset-bottom)]"
        aria-label="Main sections"
        data-testid="othex-mobile-nav"
      >
        {primary.map((item) => {
          const Icon = item.icon;
          return (
            <button
              key={item.id}
              type="button"
              className={tabClass(active === item.id)}
              aria-current={active === item.id ? 'page' : undefined}
              onClick={() => go(item.id)}
            >
              {indicator(active === item.id)}
              <Icon className="h-5 w-5" aria-hidden="true" />
              <span>{item.label}</span>
            </button>
          );
        })}
        <button
          type="button"
          className={tabClass(moreActive)}
          aria-haspopup="dialog"
          aria-expanded={moreOpen}
          onClick={() => setMoreOpen(true)}
        >
          {indicator(moreActive)}
          <Ellipsis className="h-5 w-5" aria-hidden="true" />
          <span>More</span>
        </button>
      </nav>
      <Sheet open={moreOpen} onOpenChange={setMoreOpen}>
        <SheetContent
          side="bottom"
          className="max-h-[85dvh] overflow-y-auto rounded-t-[14px] border-0 bg-card px-0 pt-4 [--sheet-pad-bottom:1rem]"
          style={{
            paddingLeft: 'max(1rem, env(safe-area-inset-left))',
            paddingRight: 'max(1rem, env(safe-area-inset-right))',
          }}
        >
          <SheetHeader className="text-left pr-10">
            <SheetTitle className="font-normal">More</SheetTitle>
            <SheetDescription asChild>
              <div>
                <MoreStatusLine
                  radioConnected={shell.statusProps.health?.radio_connected ?? null}
                />
              </div>
            </SheetDescription>
          </SheetHeader>
          <div className="mt-4 space-y-4">
            {OTHEX_NAV_GROUPS.filter((g) => g.id !== 'main').map((group) => (
              <section key={group.id} aria-label={group.title}>
                <h3 className="mb-1.5 text-xs font-normal text-muted-foreground">{group.title}</h3>
                <div className="grid grid-cols-2 gap-2">
                  {group.id === 'tools'
                    ? OTHEX_TOOLS.map((tool) => (
                        <NavButton
                          key={tool.id}
                          item={tool}
                          active={activeTool === tool.id}
                          pressed={tool.id === 'cracker' ? !!showCracker : undefined}
                          onClick={() => pickTool(tool.id)}
                          className={moreRow}
                          compact
                        />
                      ))
                    : groupItems(group).map((item) => (
                        <NavButton
                          key={item.id}
                          item={item}
                          active={active === item.id}
                          onClick={() => go(item.id)}
                          className={moreRow}
                          compact
                        />
                      ))}
                </div>
              </section>
            ))}
          </div>
          {(canInstall || canSignOut) && (
            <div className="mt-6 flex flex-col gap-1">
              {canInstall && (
                <NavButton
                  item={{
                    label: 'Install app',
                    icon: Download,
                    hint: 'Add Othex Mesh to this device',
                  }}
                  active={false}
                  onClick={() => {
                    setMoreOpen(false);
                    void promptInstall();
                  }}
                />
              )}
              {canSignOut && (
                <NavButton
                  item={SIGN_OUT_ITEM}
                  active={false}
                  onClick={() => void signOutOrSay()}
                />
              )}
            </div>
          )}
        </SheetContent>
      </Sheet>
      <RecentlyDeletedSheet
        open={deletedOpen}
        onOpenChange={setDeletedOpen}
        channels={channels ?? []}
        contacts={contacts ?? []}
      />
    </>
  );
}

// ------------------------------------------------------------------ page host

type PageComponent = ComponentType<{ arg?: string }>;

const PAGES: Record<OthexPageId, LazyExoticComponent<PageComponent>> = {
  network: lazy(() => import('./pages/NetworkPage')),
  nodes: lazy(() => import('./pages/NodesPage')),
  node: lazy(() => import('./pages/NodesPage')),
  radio: lazy(() => import('./pages/RadioPage')),
  radios: lazy(() => import('./pages/RadiosPage')),
  bot: lazy(() => import('./pages/BotPage')),
  credits: lazy(() => import('./pages/CreditsPage')),
};

class PageErrorBoundary extends Component<
  { children: ReactNode; page: string },
  { failed: boolean }
> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidUpdate(prev: { page: string }) {
    if (prev.page !== this.props.page && this.state.failed) this.setState({ failed: false });
  }
  render() {
    if (this.state.failed) {
      return (
        <div className="p-6 text-muted-foreground">
          This page could not load. Try again in a moment, or pick another section.
        </div>
      );
    }
    return this.props.children;
  }
}

/** Renders the active Othex page inside <main>, beside the core app's panes. */
export function OthexPageHost({
  route,
  shell,
  hidden,
}: {
  route: OthexRoute | null;
  shell: OthexShell;
  hidden?: boolean;
}) {
  if (!route) return null;
  const Page = PAGES[route.page];
  return (
    <OthexShellContext.Provider value={shell}>
      <div
        key={route.page}
        className={cn('ox-page-fade flex-1 min-h-0 overflow-y-auto', hidden && 'hidden')}
        data-othex-page={route.page}
      >
        <PageErrorBoundary page={route.page}>
          <Suspense fallback={<PageSkeleton label="Loading page" />}>
            <Page arg={route.arg} />
          </Suspense>
        </PageErrorBoundary>
      </div>
    </OthexShellContext.Provider>
  );
}

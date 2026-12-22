import { useEffect, useRef, useState } from 'react';

import { api } from '../api';
import { toast } from './ui/sonner';
import { Button } from './ui/button';
import { Bell, Info, Route, Star, Trash2 } from 'lucide-react';
import { DirectTraceIcon } from './DirectTraceIcon';
import { RepeaterLogin } from './RepeaterLogin';
import { ServerLoginStatusBanner } from './ServerLoginStatusBanner';
import { useRememberedServerPassword } from '../hooks/useRememberedServerPassword';
import {
  isSecretCommand,
  loadAllSends,
  paneConfirm,
  useRepeaterDashboard,
} from '../hooks/useRepeaterDashboard';
import { handleKeyboardActivate } from '../utils/a11y';
import { isValidLocation } from '../utils/pathUtils';
import { ContactStatusInfo } from './ContactStatusInfo';
import type {
  Contact,
  Conversation,
  PaneName,
  PathDiscoveryResponse,
  TelemetryHistoryEntry,
} from '../types';
import { cn } from '../lib/utils';
import { TelemetryPane } from './repeater/RepeaterTelemetryPane';
import { NeighborsPane } from './repeater/RepeaterNeighborsPane';
import { AclPane } from './repeater/RepeaterAclPane';
import { NodeInfoPane } from './repeater/RepeaterNodeInfoPane';
import { RadioSettingsPane } from './repeater/RepeaterRadioSettingsPane';
import { LppTelemetryPane } from './repeater/RepeaterLppTelemetryPane';
import { OwnerInfoPane } from './repeater/RepeaterOwnerInfoPane';
import { RegionsPane } from './repeater/RepeaterRegionsPane';
import { ActionsPane } from './repeater/RepeaterActionsPane';
import { ConsolePane } from './repeater/RepeaterConsolePane';
import { TelemetryHistoryPane } from './repeater/RepeaterTelemetryHistoryPane';
import { ContactPathDiscoveryModal } from './ContactPathDiscoveryModal';
import {
  analyzerNodeUrlFor,
  isFullPublicKey,
  useAnalyzerLookupsOn,
  useRadioListsLock,
} from '../othex/networkApi'; // Othex
import { openNodePage } from '../othex/nav'; // Othex 1.2.0: View node
import { AnalyzerLink } from '../othex/AnalyzerLink'; // Othex 1.2.0: the shared analyzer link
import { confirmRadioAction } from '../othex/ConfirmDialog'; // Othex
import { plainRadioError } from '../othex/radio/radioFacts';

// Re-export for backwards compatibility (used by repeaterFormatters.test.ts)
export { formatDuration, formatClockDrift } from './repeater/repeaterPaneShared';

// Othex 1.2.0: header actions are 44 px targets
const ICON_BUTTON =
  'inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md leading-none transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

// --- Main Dashboard ---

interface RepeaterDashboardProps {
  conversation: Conversation;
  contacts: Contact[];
  notificationsSupported: boolean;
  notificationsEnabled: boolean;
  notificationsPermission: NotificationPermission | 'unsupported';
  radioLat: number | null;
  radioLon: number | null;
  radioName: string | null;
  onTrace: () => void;
  onPathDiscovery: (publicKey: string) => Promise<PathDiscoveryResponse>;
  onToggleNotifications: () => void;
  onToggleFavorite: (type: 'channel' | 'contact', id: string) => void;
  onDeleteContact: (publicKey: string) => void;
  onOpenContactInfo?: (publicKey: string) => void;
  trackedTelemetryRepeaters: string[];
  onToggleTrackedTelemetry: (publicKey: string) => Promise<void>;
  autoLoginAndLoadAll?: boolean;
  onAutoLoginConsumed?: () => void;
}

export function RepeaterDashboard({
  conversation,
  contacts,
  notificationsSupported,
  notificationsEnabled,
  notificationsPermission,
  radioLat,
  radioLon,
  radioName,
  onTrace,
  onPathDiscovery,
  onToggleNotifications,
  onToggleFavorite,
  onDeleteContact,
  onOpenContactInfo,
  trackedTelemetryRepeaters,
  onToggleTrackedTelemetry,
  autoLoginAndLoadAll,
  onAutoLoginConsumed,
}: RepeaterDashboardProps) {
  const [pathDiscoveryOpen, setPathDiscoveryOpen] = useState(false);
  const othexListsLock = useRadioListsLock(); // Othex: protected radio keeps its contacts
  const contact = contacts.find((c) => c.public_key === conversation.id) ?? null;
  const hasAdvertLocation = isValidLocation(contact?.lat ?? null, contact?.lon ?? null);
  const {
    loggedIn,
    loginLoading,
    loginError,
    lastLoginAttempt,
    paneData,
    paneStates,
    consoleHistory,
    consoleLoading,
    login,
    loginAsGuest,
    refreshPane,
    loadAll,
    loadAllProgress,
    sendConsoleCommand,
    sendZeroHopAdvert,
    sendFloodAdvert,
    rebootRepeater,
    syncClock,
  } = useRepeaterDashboard(conversation, { hasAdvertLocation });
  const { password, setPassword, rememberPassword, setRememberPassword, persistAfterLogin } =
    useRememberedServerPassword('repeater', conversation.id);

  // Telemetry history: preload from stored data, refresh from live status
  const [telemetryHistory, setTelemetryHistory] = useState<TelemetryHistoryEntry[]>([]);
  const telemetryHistorySourceRef = useRef<'none' | 'preload' | 'live'>('none');
  const telemetryHistoryRequestRef = useRef(0);

  useEffect(() => {
    telemetryHistoryRequestRef.current += 1;
    telemetryHistorySourceRef.current = 'none';
    setTelemetryHistory([]);

    if (!loggedIn) return;

    const requestId = telemetryHistoryRequestRef.current;
    api
      .repeaterTelemetryHistory(conversation.id)
      .then((history) => {
        if (telemetryHistoryRequestRef.current !== requestId) return;
        if (telemetryHistorySourceRef.current === 'live') return;
        telemetryHistorySourceRef.current = 'preload';
        setTelemetryHistory(history);
      })
      .catch(() => {});
  }, [loggedIn, conversation.id]);

  // When a live status fetch returns embedded telemetry_history, replace local state
  useEffect(() => {
    const liveHistory = paneData.status?.telemetry_history;
    if (!liveHistory) return;
    telemetryHistorySourceRef.current = 'live';
    setTelemetryHistory(liveHistory);
  }, [paneData.status?.telemetry_history]);

  // Othex: Load All sends one request per pane, so it asks first and shows progress.
  const confirmLoadAll = (withLogin: boolean) =>
    confirmRadioAction({
      title: withLogin
        ? `Log in to ${conversation.name} and load everything?`
        : `Load everything from ${conversation.name}?`,
      sends: loadAllSends(conversation.name, withLogin),
      confirmLabel: 'Load All',
    });
  const handleLoadAll = () =>
    void confirmLoadAll(false).then((ok) => {
      if (ok) void loadAll();
    });

  // Command palette "ACL login + load all" auto-action.
  // Othex: asks first, and stops when the login fails (no requests to a repeater that refused us).
  const autoLoginConsumedRef = useRef(false);
  useEffect(() => {
    if (!autoLoginAndLoadAll || autoLoginConsumedRef.current) return;
    autoLoginConsumedRef.current = true;
    onAutoLoginConsumed?.();
    void (async () => {
      if (!(await confirmLoadAll(true))) return;
      const outcome = await loginAsGuest();
      if (outcome.ok) await loadAll();
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoLoginAndLoadAll, onAutoLoginConsumed, loginAsGuest, loadAll]);

  const isFav = contact?.favorite ?? false;
  // Othex 1.2.0: the node page (ours, and the analyzer's while lookups are on) needs a full key
  const lookupsOn = useAnalyzerLookupsOn();
  const nodeKey = isFullPublicKey(conversation.id) ? conversation.id : null;
  const analyzerUrl = lookupsOn ? analyzerNodeUrlFor(nodeKey) : null;

  // Othex: every login, pane refresh and console command goes on air, so each asks first.
  const confirmLogin = (guest: boolean) =>
    confirmRadioAction({
      title: `Log in to ${conversation.name}?`,
      sends: guest
        ? `This sends a login request with no password to ${conversation.name} over the air.`
        : `This sends a login request with the password to ${conversation.name} over the air.`,
      confirmLabel: 'Log in',
    });
  // Othex: a password is remembered only after the repeater confirmed the login.
  const handleRepeaterLogin = async (nextPassword: string) => {
    if (!(await confirmLogin(false))) return;
    const outcome = await login(nextPassword);
    persistAfterLogin(nextPassword, outcome.ok);
  };
  const handleRepeaterGuestLogin = async () => {
    if (!(await confirmLogin(true))) return;
    await loginAsGuest();
  };
  const askRefresh = (pane: PaneName) => {
    void confirmRadioAction({ ...paneConfirm(pane, conversation.name), confirmLabel: 'Ask' }).then(
      (ok) => {
        if (ok) void refreshPane(pane);
      }
    );
  };
  const handleConsoleSend = async (command: string): Promise<boolean> => {
    const shown = isSecretCommand(command)
      ? command.split(/\s+/).slice(0, 2).join(' ') + ' ...'
      : command;
    const ok = await confirmRadioAction({
      title: `Send a command to ${conversation.name}?`,
      sends: `This sends "${shown}" to ${conversation.name} over the air. The repeater acts on it right away.`,
      confirmLabel: 'Send',
    });
    if (!ok) return false;
    await sendConsoleCommand(command);
    return true;
  };

  // Loading all panes indicator
  const anyLoading = Object.values(paneStates).some((s) => s.loading);

  return (
    <div className="flex-1 flex flex-col min-h-0">
      {/* Header */}
      <header
        className={cn(
          'grid items-start gap-x-2 gap-y-0.5 px-4 py-2.5', // Othex: no divider
          contact
            ? 'grid-cols-[minmax(0,1fr)_auto] min-[1100px]:grid-cols-[minmax(0,1fr)_auto_auto]'
            : 'grid-cols-[minmax(0,1fr)_auto]'
        )}
      >
        <span className="flex min-w-0 flex-col">
          <span className="flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-0.5">
            <span className="flex min-w-0 flex-1 items-baseline gap-2">
              <h2 className="min-w-0 flex-shrink text-base font-medium">
                {onOpenContactInfo ? (
                  <button
                    type="button"
                    className="flex max-w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-sm text-left transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    aria-label={`View info for ${conversation.name}`}
                    onClick={() => onOpenContactInfo(conversation.id)}
                  >
                    <span className="truncate">{conversation.name}</span>
                    <Info
                      className="h-3.5 w-3.5 flex-shrink-0 text-muted-foreground/80"
                      aria-hidden="true"
                    />
                  </button>
                ) : (
                  <span className="truncate">{conversation.name}</span>
                )}
              </h2>
              <span
                className="min-w-0 flex-1 truncate font-mono text-[0.6875rem] leading-6 text-muted-foreground transition-colors hover:text-primary"
                role="button"
                tabIndex={0}
                onKeyDown={handleKeyboardActivate}
                onClick={() => {
                  navigator.clipboard.writeText(conversation.id);
                  toast.success('Contact key copied!');
                }}
                title="Click to copy"
              >
                {conversation.id}
              </span>
            </span>
          </span>
        </span>
        {contact && (
          <div className="col-span-2 row-start-2 min-w-0 text-[0.6875rem] text-muted-foreground min-[1100px]:col-span-1 min-[1100px]:col-start-2 min-[1100px]:row-start-1">
            <ContactStatusInfo contact={contact} ourLat={radioLat} ourLon={radioLon} />
          </div>
        )}
        {/* Othex 1.2.0: below the name and key on phones; beside them from sm up */}
        <div
          className="col-span-2 flex flex-wrap items-center gap-0.5 sm:col-span-1"
          data-testid="othex-repeater-actions"
        >
          {loggedIn && (
            <Button
              onClick={handleLoadAll}
              disabled={anyLoading}
              className="min-h-[44px] px-3 text-sm font-normal" // Othex: teal, asks first
            >
              {loadAllProgress
                ? `${loadAllProgress.done + 1} of ${loadAllProgress.total}`
                : anyLoading
                  ? 'Loading...'
                  : 'Load All'}
            </Button>
          )}
          {contact && (
            <button
              className={ICON_BUTTON}
              onClick={() => setPathDiscoveryOpen(true)}
              title="Find path: send a routed probe and see the forward and return paths"
              aria-label="Find path"
            >
              <Route className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
            </button>
          )}
          <button
            className={ICON_BUTTON}
            onClick={onTrace}
            title="Direct Trace"
            aria-label="Direct Trace"
          >
            <DirectTraceIcon className="h-4 w-4 text-muted-foreground" />
          </button>
          {notificationsSupported && (
            <button
              className={cn(ICON_BUTTON, 'w-auto min-w-11 gap-1 px-2')}
              onClick={onToggleNotifications}
              title={
                notificationsEnabled
                  ? 'Disable desktop notifications for this conversation'
                  : notificationsPermission === 'denied'
                    ? 'Notifications blocked by the browser'
                    : 'Enable desktop notifications for this conversation'
              }
              aria-label={
                notificationsEnabled
                  ? 'Disable notifications for this conversation'
                  : 'Enable notifications for this conversation'
              }
            >
              <Bell
                className={`h-4 w-4 ${notificationsEnabled ? 'text-status-connected' : 'text-muted-foreground'}`}
                fill={notificationsEnabled ? 'currentColor' : 'none'}
                aria-hidden="true"
              />
              {notificationsEnabled && (
                <span className="text-[0.6875rem] text-status-connected">
                  <span className="md:hidden">On</span>
                  <span className="hidden md:inline">Notifications On</span>
                </span>
              )}
            </button>
          )}
          <button
            className={ICON_BUTTON}
            onClick={() => onToggleFavorite('contact', conversation.id)}
            title={
              isFav
                ? 'Remove from favorites. Favorite contacts stay loaded on the radio for ACK support.'
                : 'Add to favorites. Favorite contacts stay loaded on the radio for ACK support.'
            }
            aria-label="Favorite chat"
            aria-pressed={isFav}
          >
            {isFav ? (
              <Star className="h-4 w-4 fill-current text-favorite" aria-hidden="true" />
            ) : (
              <Star className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
            )}
          </button>
          <button
            className={cn(
              ICON_BUTTON,
              'text-muted-foreground hover:bg-destructive/10 hover:text-destructive aria-disabled:opacity-50'
            )}
            onClick={
              () => (othexListsLock ? toast(othexListsLock) : onDeleteContact(conversation.id)) // Othex
            }
            title="Delete"
            aria-label="Delete"
            aria-disabled={othexListsLock ? true : undefined /* Othex */}
          >
            <Trash2 className="h-4 w-4" aria-hidden="true" />
          </button>
          {nodeKey && (
            <button
              type="button"
              className={cn(ICON_BUTTON, 'w-auto px-3 text-sm text-primary')}
              onClick={() => openNodePage(nodeKey)}
            >
              View node
            </button>
          )}
          {analyzerUrl && (
            // The shared analyzer link (new tab, no referrer), kept an icon button here.
            <AnalyzerLink
              href={analyzerUrl}
              className={cn(ICON_BUTTON, 'gap-0 text-primary hover:no-underline')}
              title="Open in mesh analyzer"
            >
              <span className="sr-only">Open in mesh analyzer</span>
            </AnalyzerLink>
          )}
        </div>
        {contact && (
          <ContactPathDiscoveryModal
            open={pathDiscoveryOpen}
            onClose={() => setPathDiscoveryOpen(false)}
            contact={contact}
            contacts={contacts}
            radioName={radioName}
            onDiscover={onPathDiscovery}
          />
        )}
      </header>
      <div data-toast-anchor="conversation" aria-hidden="true" />

      {/* Body */}
      <div className="flex-1 overflow-y-auto p-4">
        {!loggedIn ? (
          <RepeaterLogin
            repeaterName={conversation.name}
            loading={loginLoading}
            error={loginError ? plainRadioError(loginError) : loginError}
            password={password}
            onPasswordChange={setPassword}
            rememberPassword={rememberPassword}
            onRememberPasswordChange={setRememberPassword}
            onLogin={handleRepeaterLogin}
            onLoginAsGuest={handleRepeaterGuestLogin}
            contact={contact}
            contacts={contacts}
            radioName={radioName}
          />
        ) : (
          <div className="space-y-4">
            <ServerLoginStatusBanner
              attempt={
                lastLoginAttempt?.details
                  ? { ...lastLoginAttempt, details: plainRadioError(lastLoginAttempt.details) }
                  : lastLoginAttempt
              }
              loading={loginLoading}
              canRetryPassword={password.trim().length > 0}
              onRetryPassword={() => handleRepeaterLogin(password)}
              onRetryBlank={handleRepeaterGuestLogin}
              blankRetryLabel="Retry Existing-Access Login"
            />
            {/* Top row: Telemetry + Radio Settings | Node Info + Neighbors */}
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 md:items-stretch">
              <div className="flex flex-col gap-4">
                <NodeInfoPane
                  data={paneData.nodeInfo}
                  state={paneStates.nodeInfo}
                  onRefresh={() => askRefresh('nodeInfo')}
                  disabled={anyLoading}
                />
                <TelemetryPane
                  data={paneData.status}
                  state={paneStates.status}
                  onRefresh={() => askRefresh('status')}
                  disabled={anyLoading}
                  history={telemetryHistory}
                />
                <RadioSettingsPane
                  data={paneData.radioSettings}
                  state={paneStates.radioSettings}
                  onRefresh={() => askRefresh('radioSettings')}
                  disabled={anyLoading}
                  advertData={paneData.advertIntervals}
                  advertState={paneStates.advertIntervals}
                  onRefreshAdvert={() => askRefresh('advertIntervals')}
                />
                <LppTelemetryPane
                  data={paneData.lppTelemetry}
                  state={paneStates.lppTelemetry}
                  onRefresh={() => askRefresh('lppTelemetry')}
                  disabled={anyLoading}
                />
              </div>
              <div className="flex min-h-0 flex-col gap-4">
                <NeighborsPane
                  data={paneData.neighbors}
                  state={paneStates.neighbors}
                  onRefresh={() => askRefresh('neighbors')}
                  disabled={anyLoading}
                  repeaterContact={contact}
                  contacts={contacts}
                  nodeInfo={paneData.nodeInfo}
                  nodeInfoState={paneStates.nodeInfo}
                  repeaterName={conversation.name}
                />
              </div>
            </div>

            {/* Remaining panes: ACL + Regions | Owner Info + Actions */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              <div className="flex flex-col gap-4">
                <AclPane
                  data={paneData.acl}
                  state={paneStates.acl}
                  onRefresh={() => askRefresh('acl')}
                  disabled={anyLoading}
                />
                <RegionsPane
                  data={paneData.regions}
                  state={paneStates.regions}
                  onRefresh={() => askRefresh('regions')}
                  disabled={anyLoading}
                />
              </div>
              <div className="flex flex-col gap-4">
                <OwnerInfoPane
                  data={paneData.ownerInfo}
                  state={paneStates.ownerInfo}
                  onRefresh={() => askRefresh('ownerInfo')}
                  disabled={anyLoading}
                />
                <ActionsPane
                  // Othex: repeater adverts and clock sync go on air, so ask first.
                  onSendZeroHopAdvert={() =>
                    void confirmRadioAction({
                      title: `Ask ${conversation.name} for a zero-hop advert?`,
                      sends: `This sends the "advert.zerohop" command to ${conversation.name}. It then announces itself to radios that hear it directly.`,
                    }).then((ok) => {
                      if (ok) void sendZeroHopAdvert();
                    })
                  }
                  onSendFloodAdvert={() =>
                    void confirmRadioAction({
                      title: `Ask ${conversation.name} for a flood advert?`,
                      sends: `This sends the "advert" command to ${conversation.name}. It then floods an advert that every repeater in range passes on.`,
                    }).then((ok) => {
                      if (ok) void sendFloodAdvert();
                    })
                  }
                  onSyncClock={() =>
                    void confirmRadioAction({
                      title: `Set the clock on ${conversation.name}?`,
                      sends: `This sends a "time" command to ${conversation.name} with this device's current time.`,
                    }).then((ok) => {
                      if (ok) void syncClock();
                    })
                  }
                  onReboot={() =>
                    void confirmRadioAction({
                      title: `Reboot ${conversation.name}?`,
                      sends: `This sends the "reboot" command to ${conversation.name}. It drops off the mesh for a few seconds and you need to log in again.`,
                      confirmLabel: 'Reboot',
                    }).then((ok) => {
                      if (ok) void rebootRepeater();
                    })
                  }
                  consoleLoading={consoleLoading}
                />
              </div>
            </div>

            {/* Console — full width */}
            <ConsolePane
              history={consoleHistory}
              loading={consoleLoading}
              onSend={handleConsoleSend}
            />

            {/* Telemetry history chart — full width, below console */}
            <TelemetryHistoryPane
              entries={telemetryHistory}
              publicKey={conversation.id}
              contacts={contacts}
              trackedTelemetryRepeaters={trackedTelemetryRepeaters}
              onToggleTrackedTelemetry={onToggleTrackedTelemetry}
            />
          </div>
        )}
      </div>
    </div>
  );
}

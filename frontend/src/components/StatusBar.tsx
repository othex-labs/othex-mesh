import { useEffect, useMemo, useState } from 'react';
import {
  ArrowLeft,
  BatteryFull,
  BatteryLow,
  BatteryMedium,
  BatteryWarning,
  Menu,
  Moon,
  Search,
  Settings as SettingsIcon,
  Sun,
  X,
} from 'lucide-react';
import type { HealthStatus, RadioConfig } from '../types';
import { api } from '../api';
import { toast } from './ui/sonner';
import { applyTheme, getEffectiveTheme, THEME_CHANGE_EVENT } from '../utils/theme';
import { isLightTheme, nextToggleTheme } from '../othex/theme'; // Othex
import { useServerReachable } from '../othex/capabilities'; // Othex
import { BRIDGE_NO_ANSWER } from '../othex/apiErrors'; // Othex
import { openCommandPalette } from './CommandPalette'; // Othex
import { HeaderRadioSwitcher, headerRadioState, useHeaderRadio } from '../othex/RadioSwitcher'; // Othex
import { hasManyRadios } from '../othex/radioChoice'; // Othex
import { useRadios } from '../othex/useRadios'; // Othex
import type { CardRadio } from '../othex/radio/RadioCard'; // Othex
import {
  BATTERY_DISPLAY_CHANGE_EVENT,
  getShowBatteryPercent,
  getShowBatteryVoltage,
  mvToPercent,
} from '../utils/batteryDisplay';
import {
  STATUS_DOT_PULSE_CHANGE_EVENT,
  STATUS_DOT_PULSE_DURATION_MS,
  STATUS_DOT_PULSE_PACKET_EVENT,
  getStatusDotPulseEnabled,
  pulseColorFor,
  type StatusDotPulseKind,
} from '../utils/statusDotPulse';
import { cn } from '@/lib/utils';

interface StatusBarProps {
  health: HealthStatus | null;
  config: RadioConfig | null;
  settingsMode?: boolean;
  onSettingsClick: () => void;
  onMenuClick?: () => void;
  /** Othex 1.2.0: the status words link to the Network page. */
  onStatusClick?: () => void;
}

export function StatusBar({
  health,
  config,
  settingsMode = false,
  onSettingsClick,
  onMenuClick,
  onStatusClick,
}: StatusBarProps) {
  // Othex: with several radios the bar speaks for the one picked in its switcher
  const otherRadio = useHeaderRadio();
  const many = hasManyRadios(useRadios());
  const batteryInfo = useBatteryInfo(health, otherRadio);
  const { radioState, connected, serverUp, statusLabel } = useRadioStatus(health, otherRadio);
  const radioName = otherRadio ? otherRadio.name || otherRadio.label : config?.name || 'Unnamed';
  const publicKey = otherRadio ? otherRadio.pubkey : (config?.public_key ?? null);
  const [reconnecting, setReconnecting] = useState(false);
  const [pulseEnabled, setPulseEnabled] = useState(getStatusDotPulseEnabled);
  const [pulseKind, setPulseKind] = useState<StatusDotPulseKind | null>(null);

  useEffect(() => {
    const handler = () => setPulseEnabled(getStatusDotPulseEnabled());
    window.addEventListener(STATUS_DOT_PULSE_CHANGE_EVENT, handler);
    return () => window.removeEventListener(STATUS_DOT_PULSE_CHANGE_EVENT, handler);
  }, []);

  useEffect(() => {
    if (!pulseEnabled) {
      setPulseKind(null);
      return;
    }
    let timer: number | null = null;
    const handler = (event: Event) => {
      const kind = (event as CustomEvent<StatusDotPulseKind>).detail;
      setPulseKind(kind);
      if (timer !== null) {
        window.clearTimeout(timer);
      }
      timer = window.setTimeout(() => {
        setPulseKind(null);
        timer = null;
      }, STATUS_DOT_PULSE_DURATION_MS);
    };
    window.addEventListener(STATUS_DOT_PULSE_PACKET_EVENT, handler);
    return () => {
      window.removeEventListener(STATUS_DOT_PULSE_PACKET_EVENT, handler);
      if (timer !== null) {
        window.clearTimeout(timer);
      }
    };
  }, [pulseEnabled]);

  const handleReconnect = async () => {
    setReconnecting(true);
    try {
      const result = await api.reconnectRadio();
      if (result.connected) {
        toast.success('Reconnected', { description: result.message });
      }
    } catch {
      // Othex: plain words, not the bridge's socket error
      toast.error('Reconnection failed', { description: BRIDGE_NO_ANSWER });
    } finally {
      setReconnecting(false);
    }
  };

  const theme = useThemeToggle();
  const iconButton = ICON_BUTTON;
  const showReconnect =
    !otherRadio && serverUp && (radioState === 'disconnected' || radioState === 'paused');
  // Othex 1.2.0: below 400px the word mark gives way whenever the status needs the room.
  const statusNeedsRoom = showReconnect || !serverUp || !connected;

  const statusDot = (
    <div
      className={cn(
        'h-2 w-2 shrink-0 rounded-full transition-colors',
        !serverUp
          ? 'bg-[hsl(var(--ox-tone-warn))]'
          : radioState === 'initializing' || radioState === 'connecting'
            ? 'bg-warning'
            : connected
              ? pulseKind
                ? ''
                : 'bg-status-connected shadow-[0_0_6px_hsl(var(--status-connected)/0.5)]'
              : 'bg-status-disconnected'
      )}
      style={
        serverUp && connected && pulseKind
          ? { backgroundColor: pulseColorFor(pulseKind) }
          : undefined
      }
      aria-hidden="true"
    />
  );
  // The dot and the words on every screen size (12px; two short lines at most when tight).
  const statusBody = (
    <span role="status" aria-label={statusLabel} className="flex min-w-0 items-center gap-1.5">
      {statusDot}
      <span className="line-clamp-2 text-xs leading-tight text-muted-foreground">
        {statusLabel}
      </span>
    </span>
  );

  return (
    <header className="flex min-h-[52px] items-center gap-1 bg-card px-1 text-xs sm:gap-2 sm:px-3">
      {/* Othex 1.2.0: on phones, a 44px way back out of Settings where the menu button sits */}
      {settingsMode && (
        <button
          type="button"
          onClick={onSettingsClick}
          className={cn(
            iconButton,
            'md:hidden [@media(max-width:1023px)_and_(max-height:499px)]:inline-flex'
          )}
          aria-label="Close settings"
          title="Close settings"
        >
          <ArrowLeft className="h-5 w-5" aria-hidden="true" />
        </button>
      )}
      {/* Menu button: small screens, and short landscape screens (Othex 1.2.0) */}
      {onMenuClick && (
        <button
          type="button"
          onClick={onMenuClick}
          className={cn(
            iconButton,
            'md:hidden [@media(max-width:1023px)_and_(max-height:499px)]:inline-flex'
          )}
          aria-label="Open menu"
        >
          <Menu className="h-5 w-5" aria-hidden="true" />
        </button>
      )}

      <h1
        className="mr-auto flex min-w-0 items-center gap-1.5 whitespace-nowrap pl-1 text-base font-medium tracking-tight text-foreground"
        aria-label="Othex Mesh"
      >
        <svg
          className="h-4 w-4 shrink-0 text-foreground"
          viewBox="0 0 512 512"
          fill="currentColor"
          aria-hidden="true"
        >
          <path d="m455.68 85.902c-31.289 0-56.32 25.031-56.32 56.32 0 11.379 3.4141 21.617 8.5352 30.152l-106.38 135.39c12.516 6.2578 23.895 15.359 32.996 25.602l107.52-136.54c4.5508 1.1367 9.1016 1.707 13.652 1.707 31.289 0 56.32-25.031 56.32-56.32 0-30.719-25.031-56.32-56.32-56.32z" />
          <path d="m256 343.04c-5.6875 0-10.809 0.57031-15.93 2.2773l-106.38-135.96c-9.1016 10.809-20.48 19.344-32.996 25.602l106.38 135.96c-5.1211 8.5352-7.3945 18.203-7.3945 28.445 0 31.289 25.031 56.32 56.32 56.32s56.32-25.031 56.32-56.32c0-31.293-25.031-56.324-56.32-56.324z" />
          <path d="m356.69 114.91c3.9805-13.652 10.238-26.738 19.344-37.547-38.113-13.652-78.508-21.047-120.04-21.047-59.164 0-115.48 14.789-166.12 42.668-9.1016-6.8281-21.051-10.809-33.562-10.809-31.289-0.57031-56.32 25.027-56.32 55.75 0 31.289 25.031 56.32 56.32 56.32 31.289 0 56.32-25.031 56.32-56.32 0-3.4141-0.57031-6.8281-1.1367-9.6719 44.371-23.895 93.297-36.41 144.5-36.41 34.703 0 68.836 5.6914 100.69 17.066z" />
        </svg>
        {/* Othex: the word mark gives way to Reconnect on narrow screens */}
        <span
          className={cn(
            'truncate',
            many ? 'max-md:hidden' : statusNeedsRoom && 'max-[399px]:hidden'
          )}
        >
          Othex Mesh
        </span>
      </h1>

      {onStatusClick ? (
        <a
          href="#othex/network"
          onClick={(event) => {
            event.preventDefault();
            onStatusClick();
          }}
          title="Open Network"
          className="flex min-h-[44px] min-w-0 items-center rounded-[10px] px-1.5 transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          data-testid="status-link"
        >
          {statusBody}
        </a>
      ) : (
        <div className="flex min-h-[44px] min-w-0 items-center px-1">{statusBody}</div>
      )}

      {connected && batteryInfo && (
        <div
          className={cn('flex items-center gap-1 px-1', batteryInfo.color)}
          title={`Battery: ${batteryInfo.pct}% (${(batteryInfo.mv / 1000).toFixed(2)}V)`}
          role="status"
          aria-label={`Battery ${batteryInfo.pct} percent`}
        >
          <batteryInfo.Icon className="h-4 w-4" aria-hidden="true" />
          <span className="hidden sm:inline text-[0.6875rem]">{batteryInfo.label}</span>
        </div>
      )}

      {/* Othex: which radio, by its owner's label; on small screens too (tight: in the menu) */}
      <HeaderRadioSwitcher
        className={cn('max-w-[7rem] sm:max-w-[14rem]', statusNeedsRoom && 'max-[399px]:hidden')}
      />

      {(config || otherRadio) && (
        // Othex: from md up the menu (and its status strip) is gone, so the radio's name shows here
        <div className="hidden md:flex min-w-0 items-center gap-2 text-muted-foreground">
          <span
            className={cn(
              'max-w-[12rem] truncate text-foreground font-medium lg:max-w-none',
              many && 'max-lg:hidden'
            )}
          >
            {radioName}
          </span>
          {publicKey && (
            <button
              type="button"
              className="min-h-[44px] rounded-[10px] px-2 font-mono text-[0.6875rem] text-muted-foreground transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              onClick={() => copyPublicKey(publicKey)}
              title={`${publicKey.toLowerCase()} (click to copy)`}
              aria-label="Copy public key"
            >
              {/* Othex: the first 12 characters; the full key is copied */}
              {publicKey.toLowerCase().slice(0, 12)}…
            </button>
          )}
        </div>
      )}

      {showReconnect && (
        <button
          type="button"
          onClick={handleReconnect}
          disabled={reconnecting}
          className="min-h-[44px] shrink-0 rounded-[10px] bg-primary px-3 text-xs font-medium text-primary-foreground transition-colors hover:bg-primary/90 disabled:cursor-not-allowed focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {reconnecting ? 'Reconnecting...' : radioState === 'paused' ? 'Connect' : 'Reconnect'}
        </button>
      )}
      <button
        type="button"
        onClick={openCommandPalette}
        className={iconButton}
        aria-label="Search and jump"
        title="Search and jump (Ctrl+K)"
      >
        <Search className="h-5 w-5" aria-hidden="true" />
      </button>
      <button
        type="button"
        onClick={onSettingsClick}
        className={cn(
          'hidden md:inline-flex min-h-[44px] items-center gap-2 rounded-[10px] px-3 text-xs transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
          settingsMode
            ? 'bg-primary text-primary-foreground hover:bg-primary/90'
            : 'text-muted-foreground hover:bg-accent hover:text-foreground'
        )}
      >
        {!settingsMode && <SettingsIcon className="h-4 w-4" aria-hidden="true" />}
        {settingsMode ? 'Back to Chat' : 'Settings'}
      </button>
      <button
        type="button"
        onClick={theme.toggle}
        className={cn(iconButton, 'hidden md:inline-flex')}
        title={theme.label}
        aria-label={theme.label}
      >
        {theme.lightNow ? (
          <Moon className="h-5 w-5" aria-hidden="true" />
        ) : (
          <Sun className="h-5 w-5" aria-hidden="true" />
        )}
      </button>
    </header>
  );
}

/** Othex: the battery reading as the status bar shows it, or null. */
function useBatteryInfo(health: HealthStatus | null, other: CardRadio | null) {
  const [showBatteryPercent, setShowBatteryPercent] = useState(getShowBatteryPercent);
  const [showBatteryVoltage, setShowBatteryVoltage] = useState(getShowBatteryVoltage);

  useEffect(() => {
    const handler = () => {
      setShowBatteryPercent(getShowBatteryPercent());
      setShowBatteryVoltage(getShowBatteryVoltage());
    };
    window.addEventListener(BATTERY_DISPLAY_CHANGE_EVENT, handler);
    return () => window.removeEventListener(BATTERY_DISPLAY_CHANGE_EVENT, handler);
  }, []);

  const batteryMv = other ? other.battery_mv : health?.radio_stats?.battery_mv;
  const batteryInfo = useMemo(() => {
    if ((!showBatteryPercent && !showBatteryVoltage) || !batteryMv || batteryMv <= 0) return null;
    const pct = mvToPercent(batteryMv);
    const Icon =
      pct >= 80 ? BatteryFull : pct >= 40 ? BatteryMedium : pct >= 15 ? BatteryLow : BatteryWarning;
    const color =
      pct >= 40 ? 'text-status-connected' : pct >= 15 ? 'text-warning' : 'text-destructive';
    const label =
      showBatteryPercent && showBatteryVoltage
        ? `${pct}% (${batteryMv}mV)`
        : showBatteryPercent
          ? `${pct}%`
          : `${batteryMv}mV`;
    return { pct, Icon, color, label, mv: batteryMv };
  }, [batteryMv, showBatteryPercent, showBatteryVoltage]);
  return batteryInfo;
}

/** Othex: the radio and server state in plain words. */
function useRadioStatus(health: HealthStatus | null, other: CardRadio | null) {
  const radioState = other
    ? headerRadioState(other)
    : (health?.radio_state ??
      (health?.radio_initializing
        ? 'initializing'
        : health?.radio_connected
          ? 'connected'
          : 'disconnected'));
  const connected = other ? other.online : (health?.radio_connected ?? false);
  const serverUp = useServerReachable(); // Othex: say "server" when the server is the problem
  const statusLabel = !serverUp
    ? 'Server not reachable'
    : radioState === 'paused'
      ? 'Radio Paused'
      : radioState === 'connecting'
        ? 'Radio Connecting'
        : radioState === 'initializing'
          ? 'Radio Initializing'
          : connected
            ? 'Radio OK'
            : 'Radio Disconnected';
  return { radioState, connected, serverUp, statusLabel };
}

/** Othex: the Othex dark / Othex light toggle, following the effective theme. */
function useThemeToggle() {
  // Track the *effective* theme (follow-os is resolved to original/light) so the
  // toggle icon and action match what the user currently sees rendered.
  const [currentTheme, setCurrentTheme] = useState(getEffectiveTheme);
  useEffect(() => {
    const syncEffective = () => setCurrentTheme(getEffectiveTheme());
    window.addEventListener(THEME_CHANGE_EVENT, syncEffective);

    // When saved theme is "follow-os", OS appearance changes alter the effective
    // theme without firing a THEME_CHANGE_EVENT, so also watch matchMedia.
    const mql =
      typeof window.matchMedia === 'function'
        ? window.matchMedia('(prefers-color-scheme: light)')
        : null;
    if (mql) {
      if (typeof mql.addEventListener === 'function') {
        mql.addEventListener('change', syncEffective);
      } else if (typeof (mql as MediaQueryList).addListener === 'function') {
        (mql as MediaQueryList).addListener(syncEffective);
      }
    }

    return () => {
      window.removeEventListener(THEME_CHANGE_EVENT, syncEffective);
      if (mql) {
        if (typeof mql.removeEventListener === 'function') {
          mql.removeEventListener('change', syncEffective);
        } else if (typeof (mql as MediaQueryList).removeListener === 'function') {
          (mql as MediaQueryList).removeListener(syncEffective);
        }
      }
    };
  }, []);
  // Othex: the toggle switches between Othex (dark) and Othex light
  const lightNow = isLightTheme(currentTheme);
  const themeToggleLabel = lightNow ? 'Switch to Othex dark' : 'Switch to Othex light';
  const handleThemeToggle = () => {
    const nextTheme = nextToggleTheme(currentTheme);
    applyTheme(nextTheme);
    setCurrentTheme(nextTheme);
  };
  return { lightNow, label: themeToggleLabel, toggle: handleThemeToggle };
}

const ICON_BUTTON =
  'inline-flex h-11 min-h-[44px] w-11 min-w-[44px] shrink-0 items-center justify-center rounded-[10px] text-muted-foreground transition-colors hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

function copyPublicKey(key: string) {
  navigator.clipboard.writeText(key);
  toast.success('Public key copied!');
}

/**
 * Othex: on top of the menu sheet (small screens), what the wide status bar
 * shows that the small one has no room for: the radio status in words, the
 * battery reading, the radio name and key, Settings and the theme toggle.
 * A 44px close button sits top right, beside the status and radio name;
 * swiping and tapping outside still close the menu too.
 */
export function MenuStatusStrip({
  health,
  config,
  onSettingsClick,
  onClose,
}: {
  health: HealthStatus | null;
  config: RadioConfig | null;
  onSettingsClick: () => void;
  onClose?: () => void;
}) {
  const otherRadio = useHeaderRadio();
  const batteryInfo = useBatteryInfo(health, otherRadio);
  const { connected, statusLabel } = useRadioStatus(health, otherRadio);
  const radioName = otherRadio ? otherRadio.name || otherRadio.label : config?.name || 'Unnamed';
  const publicKey = otherRadio ? otherRadio.pubkey : (config?.public_key ?? null);
  const theme = useThemeToggle();
  return (
    <div className="px-3 pt-1 pb-1" data-testid="menu-status">
      <div className="flex items-start gap-1">
        <div className="min-w-0 flex-1 pt-2">
          <p className="flex flex-wrap items-center gap-x-2 text-xs text-muted-foreground">
            <span>{statusLabel}</span>
            {connected && batteryInfo ? (
              <span className={batteryInfo.color}>Battery {batteryInfo.label}</span>
            ) : null}
          </p>
          {config || otherRadio ? (
            // its own line: the drawer is narrow, and similar names must stay readable
            <p className="mt-1 break-words text-sm text-foreground">{radioName}</p>
          ) : null}
          <HeaderRadioSwitcher className="-ml-2 w-fit max-w-full" onNavigate={onClose} />
        </div>
        {onClose ? (
          <button
            type="button"
            onClick={onClose}
            className={cn(ICON_BUTTON, '-mr-1')}
            title="Close menu"
            aria-label="Close menu"
          >
            <X className="h-5 w-5" aria-hidden="true" />
          </button>
        ) : null}
      </div>
      <div className="flex min-w-0 items-center gap-1">
        {publicKey ? (
          <>
            <button
              type="button"
              className="min-h-[44px] shrink-0 rounded-[10px] px-2 font-mono text-[0.6875rem] text-muted-foreground transition-colors hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              onClick={() => copyPublicKey(publicKey)}
              title={`${publicKey.toLowerCase()} (tap to copy)`}
              aria-label="Copy public key"
            >
              {publicKey.toLowerCase().slice(0, 8)}…
            </button>
          </>
        ) : null}
        <span className="flex-1" />
        <button
          type="button"
          onClick={onSettingsClick}
          className={ICON_BUTTON}
          title="Settings"
          aria-label="Settings"
        >
          <SettingsIcon className="h-5 w-5" aria-hidden="true" />
        </button>
        <button
          type="button"
          onClick={theme.toggle}
          className={ICON_BUTTON}
          title={theme.label}
          aria-label={theme.label}
        >
          {theme.lightNow ? (
            <Moon className="h-5 w-5" aria-hidden="true" />
          ) : (
            <Sun className="h-5 w-5" aria-hidden="true" />
          )}
        </button>
      </div>
    </div>
  );
}

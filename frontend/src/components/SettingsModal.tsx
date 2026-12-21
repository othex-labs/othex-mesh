import { useState, useEffect, useRef, type ReactNode } from 'react';
import { ChevronDown } from 'lucide-react';
import type {
  AppSettings,
  AppSettingsUpdate,
  Channel,
  Contact,
  HealthStatus,
  RadioAdvertMode,
  RadioConfig,
  RadioConfigUpdate,
  RadioDiscoveryResponse,
  RadioDiscoveryTarget,
  RadioRegionDiscoveryResponse,
} from '../types';
import type { LocalLabel } from '../utils/localLabel';
import {
  SETTINGS_SECTION_ICONS,
  SETTINGS_SECTION_LABELS,
  type SettingsSection,
} from './settings/settingsConstants';

import { SettingsLocalSection } from './settings/SettingsLocalSection';
import { SettingsRadioAppSection } from './settings/SettingsRadioAppSection';
import { SettingsFanoutSection } from './settings/SettingsFanoutSection';
import { SettingsDatabaseSection } from './settings/SettingsDatabaseSection';
import { SettingsStatisticsSection } from './settings/SettingsStatisticsSection';
import { SettingsAboutSection } from './settings/SettingsAboutSection';
import { withRadioConfirms } from '../othex/radioConfirm'; // Othex
import { SoundSettings } from '../othex/sound/SoundSettings'; // Othex
import { MeshpicSettings } from '../othex/meshpic/MeshpicSettings'; // Othex
import { AnalyzerSettings } from '../othex/AnalyzerSettings'; // Othex 1.1.7
import { RadioSettingsCard } from '../othex/settings/RadioSettingsCard'; // Othex
import { parseHashSettingsSection } from '../utils/urlHash';
import { scrollBehavior } from '../othex/useReducedMotion';
import { cn } from '@/lib/utils';
import { PageSkeleton } from '../othex/ui';

interface SettingsModalBaseProps {
  open: boolean;
  pageMode?: boolean;
  config: RadioConfig | null;
  health: HealthStatus | null;
  appSettings: AppSettings | null;
  onClose: () => void;
  onSave: (update: RadioConfigUpdate) => Promise<void>;
  onSaveAppSettings: (update: AppSettingsUpdate) => Promise<void>;
  onSetPrivateKey: (key: string) => Promise<void>;
  onReboot: () => Promise<void>;
  onDisconnect: () => Promise<void>;
  onReconnect: () => Promise<void>;
  onAdvertise: (mode: RadioAdvertMode) => Promise<void>;
  meshDiscovery: RadioDiscoveryResponse | null;
  meshDiscoveryLoadingTarget: RadioDiscoveryTarget | null;
  onDiscoverMesh: (target: RadioDiscoveryTarget) => Promise<void>;
  regionDiscovery: RadioRegionDiscoveryResponse | null;
  regionDiscoveryLoading: boolean;
  onDiscoverRegions: (publicKeys?: string[]) => Promise<void>;
  onHealthRefresh: () => Promise<void>;
  onRefreshAppSettings: () => Promise<void>;
  onLocalLabelChange?: (label: LocalLabel) => void;
  blockedKeys?: string[];
  blockedNames?: string[];
  onToggleBlockedKey?: (key: string) => void;
  onToggleBlockedName?: (name: string) => void;
  contacts?: Contact[];
  channels?: Channel[];
  onBulkDeleteContacts?: (deletedKeys: string[]) => void;
  trackedTelemetryRepeaters?: string[];
  onToggleTrackedTelemetry?: (publicKey: string) => Promise<void>;
  trackedTelemetryContacts?: string[];
  onToggleTrackedTelemetryContact?: (publicKey: string) => Promise<void>;
}

export type SettingsModalProps = SettingsModalBaseProps &
  (
    | { externalSidebarNav: true; desktopSection: SettingsSection }
    | { externalSidebarNav?: false; desktopSection?: never }
  );

export function SettingsModal(props: SettingsModalProps) {
  const {
    open,
    pageMode = false,
    config,
    health,
    appSettings,
    onSave,
    onSaveAppSettings,
    onSetPrivateKey,
    onReboot,
    onDisconnect,
    onReconnect,
    onAdvertise,
    onDiscoverMesh,
    onDiscoverRegions,
    onHealthRefresh,
    onRefreshAppSettings,
    onLocalLabelChange,
    blockedKeys,
    blockedNames,
    onToggleBlockedKey,
    onToggleBlockedName,
    contacts,
    channels,
    onBulkDeleteContacts,
    trackedTelemetryRepeaters,
    onToggleTrackedTelemetry,
    trackedTelemetryContacts,
    onToggleTrackedTelemetryContact,
  } = props;
  const externalSidebarNav = props.externalSidebarNav === true;
  const desktopSection = props.externalSidebarNav ? props.desktopSection : undefined;

  const getIsMobileLayout = () => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
    return window.matchMedia('(max-width: 767px)').matches;
  };

  const [isMobileLayout, setIsMobileLayout] = useState(getIsMobileLayout);
  const externalDesktopSidebarMode = externalSidebarNav && !isMobileLayout;
  // Othex: one section open at a time; a deep link (#settings/<section>) opens its section.
  const [openSection, setOpenSection] = useState<SettingsSection | null>(() =>
    typeof window === 'undefined' ? null : parseHashSettingsSection()
  );
  const containerRef = useRef<HTMLDivElement>(null);
  const scrollTargetRef = useRef<SettingsSection | null>(openSection);
  const lastDesktopSectionRef = useRef(desktopSection);

  // Refresh settings from server when modal opens
  useEffect(() => {
    if (open || pageMode) {
      onRefreshAppSettings();
    }
  }, [open, pageMode, onRefreshAppSettings]);

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;

    const query = window.matchMedia('(max-width: 767px)');
    const onChange = (event: MediaQueryListEvent) => {
      setIsMobileLayout(event.matches);
    };

    setIsMobileLayout(query.matches);

    if (typeof query.addEventListener === 'function') {
      query.addEventListener('change', onChange);
      return () => query.removeEventListener('change', onChange);
    }

    query.addListener(onChange);
    return () => query.removeListener(onChange);
  }, []);

  // Othex: picking a section elsewhere (palette, deep link) opens it here too.
  useEffect(() => {
    if (desktopSection === lastDesktopSectionRef.current) return;
    lastDesktopSectionRef.current = desktopSection;
    if (desktopSection) {
      scrollTargetRef.current = desktopSection;
      setOpenSection(desktopSection);
    }
  }, [desktopSection]);

  useEffect(() => {
    const onHash = () => {
      const section = parseHashSettingsSection();
      if (section) {
        scrollTargetRef.current = section;
        setOpenSection(section);
      }
    };
    window.addEventListener('hashchange', onHash);
    return () => window.removeEventListener('hashchange', onHash);
  }, []);

  // Scroll a section opened by a link into view (the accordion layout only).
  useEffect(() => {
    const target = scrollTargetRef.current;
    if (!target || externalDesktopSidebarMode || openSection !== target) return;
    scrollTargetRef.current = null;
    const el = containerRef.current?.querySelector<HTMLElement>(`[data-section="${target}"]`);
    if (el && typeof el.scrollIntoView === 'function') {
      el.scrollIntoView({ block: 'start', behavior: scrollBehavior() });
    }
  }, [openSection, externalDesktopSidebarMode]);

  const toggleSection = (section: SettingsSection) => {
    setOpenSection((prev) => (prev === section ? null : section));
  };

  const isSectionVisible = (section: SettingsSection) =>
    externalDesktopSidebarMode ? desktopSection === section : openSection === section;

  const showSectionButton = !externalDesktopSidebarMode;
  const shouldRenderSection = (section: SettingsSection) =>
    !externalDesktopSidebarMode || desktopSection === section;

  const sectionWrapperClass = '';

  // Othex: no divider lines; the open section sits on the page, its header above it.
  const sectionContentClass = 'mx-auto w-full max-w-[800px] space-y-4 p-4';

  const settingsContainerClass = externalDesktopSidebarMode
    ? 'w-full h-full min-w-0 overflow-x-hidden overflow-y-auto [contain:layout_paint]'
    : 'w-full h-full min-w-0 overflow-x-hidden overflow-y-auto space-y-1 [contain:layout_paint]';

  const sectionButtonClasses =
    'w-full min-h-[44px] flex items-center justify-between gap-3 rounded-[10px] px-4 py-2 text-left hover:bg-accent/50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset';

  const renderSectionHeader = (section: SettingsSection): ReactNode => {
    if (!showSectionButton) return null;
    const Icon = SETTINGS_SECTION_ICONS[section];
    return (
      <button
        type="button"
        className={sectionButtonClasses}
        aria-expanded={openSection === section}
        onClick={() => toggleSection(section)}
      >
        <span className="inline-flex items-center gap-2 font-medium" role="heading" aria-level={3}>
          <Icon className="h-4 w-4 text-muted-foreground" aria-hidden="true" />
          <span>{SETTINGS_SECTION_LABELS[section]}</span>
        </span>
        <ChevronDown
          className={cn(
            'h-4 w-4 shrink-0 text-muted-foreground transition-transform',
            openSection === section && 'rotate-180'
          )}
          aria-hidden="true"
        />
      </button>
    );
  };

  if (!pageMode && !open) {
    return null;
  }

  // Othex: every radio action in the radio section asks first, like the Radio page.
  const othexRadio = withRadioConfirms(
    {
      onSave,
      onSaveAppSettings,
      onSetPrivateKey,
      onReboot,
      onDisconnect,
      onReconnect,
      onAdvertise,
      onDiscoverMesh,
      onDiscoverRegions,
    },
    config?.name
  );

  return (
    <div className={settingsContainerClass} ref={containerRef} data-settings-body="">
      {shouldRenderSection('radio') && (
        <section className={sectionWrapperClass} data-section="radio">
          {renderSectionHeader('radio')}
          {/* Othex: the radio's settings live on the Radio page; only the connection stays here */}
          {isSectionVisible('radio') && (
            <RadioSettingsCard
              health={health}
              onDisconnect={othexRadio.onDisconnect}
              onReconnect={othexRadio.onReconnect}
              className={sectionContentClass}
            />
          )}
        </section>
      )}

      {/* Othex: message sounds and alerts, kept on this device */}
      {shouldRenderSection('sounds') && (
        <section className={sectionWrapperClass} data-section="sounds">
          {renderSectionHeader('sounds')}
          {isSectionVisible('sounds') && (
            <SoundSettings
              contacts={contacts}
              channels={channels}
              className={sectionContentClass}
            />
          )}
        </section>
      )}

      {/* Othex: images (meshpic links), kept on this device */}
      {shouldRenderSection('images') && (
        <section className={sectionWrapperClass} data-section="images">
          {renderSectionHeader('images')}
          {isSectionVisible('images') && <MeshpicSettings className={sectionContentClass} />}
        </section>
      )}

      {/* Othex 1.1.7: analyzer lookups after our own channel sends (server-wide) */}
      {shouldRenderSection('analyzer') && (
        <section className={sectionWrapperClass} data-section="analyzer">
          {renderSectionHeader('analyzer')}
          {isSectionVisible('analyzer') && <AnalyzerSettings className={sectionContentClass} />}
        </section>
      )}

      {shouldRenderSection('local') && (
        <section className={sectionWrapperClass} data-section="local">
          {renderSectionHeader('local')}
          {isSectionVisible('local') && (
            <SettingsLocalSection
              onLocalLabelChange={onLocalLabelChange}
              contacts={contacts}
              channels={channels}
              className={sectionContentClass}
            />
          )}
        </section>
      )}

      {shouldRenderSection('radio-app') && (
        <section className={sectionWrapperClass} data-section="radio-app">
          {renderSectionHeader('radio-app')}
          {isSectionVisible('radio-app') &&
            (appSettings ? (
              <SettingsRadioAppSection
                appSettings={appSettings}
                onSaveAppSettings={onSaveAppSettings}
                blockedKeys={blockedKeys}
                blockedNames={blockedNames}
                onToggleBlockedKey={onToggleBlockedKey}
                onToggleBlockedName={onToggleBlockedName}
                contacts={contacts}
                onBulkDeleteContacts={onBulkDeleteContacts}
                trackedTelemetryRepeaters={trackedTelemetryRepeaters}
                onToggleTrackedTelemetry={onToggleTrackedTelemetry}
                trackedTelemetryContacts={trackedTelemetryContacts}
                onToggleTrackedTelemetryContact={onToggleTrackedTelemetryContact}
                className={sectionContentClass}
              />
            ) : (
              <PageSkeleton
                label="Loading app settings"
                rows={3}
                header={false}
                className={sectionContentClass}
              />
            ))}
        </section>
      )}

      {shouldRenderSection('database') && (
        <section className={sectionWrapperClass} data-section="database">
          {renderSectionHeader('database')}
          {isSectionVisible('database') &&
            (appSettings ? (
              <SettingsDatabaseSection
                appSettings={appSettings}
                health={health}
                onSaveAppSettings={onSaveAppSettings}
                onHealthRefresh={onHealthRefresh}
                className={sectionContentClass}
              />
            ) : (
              <PageSkeleton
                label="Loading app settings"
                rows={3}
                header={false}
                className={sectionContentClass}
              />
            ))}
        </section>
      )}

      {shouldRenderSection('fanout') && (
        <section className={sectionWrapperClass} data-section="fanout">
          {renderSectionHeader('fanout')}
          {isSectionVisible('fanout') && (
            <SettingsFanoutSection
              health={health}
              onHealthRefresh={onHealthRefresh}
              className={sectionContentClass}
            />
          )}
        </section>
      )}

      {shouldRenderSection('statistics') && (
        <section className={sectionWrapperClass} data-section="statistics">
          {renderSectionHeader('statistics')}
          {isSectionVisible('statistics') && (
            <SettingsStatisticsSection className={sectionContentClass} />
          )}
        </section>
      )}

      {shouldRenderSection('about') && (
        <section className={sectionWrapperClass} data-section="about">
          {renderSectionHeader('about')}
          {isSectionVisible('about') && (
            <SettingsAboutSection health={health} className={sectionContentClass} />
          )}
        </section>
      )}
    </div>
  );
}

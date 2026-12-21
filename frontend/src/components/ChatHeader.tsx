import { useEffect, useState } from 'react';
import {
  ArrowLeft,
  Bell,
  BellOff,
  ChevronsLeftRight,
  Globe2,
  Info,
  KeyRound,
  MoreVertical,
  Route,
  Star,
  Trash2,
} from 'lucide-react';
import { toast } from './ui/sonner';
import { DirectTraceIcon } from './DirectTraceIcon';
import { ContactPathDiscoveryModal } from './ContactPathDiscoveryModal';
import { ChannelFloodScopeOverrideModal } from './ChannelFloodScopeOverrideModal';
import { ChannelPathHashModeOverrideModal } from './ChannelPathHashModeOverrideModal';
import { isPublicChannelKey } from '../utils/publicChannel';
import { stripRegionScopePrefix, floodScopeOverrideLabel } from '../utils/regionScope';
import { isPrefixOnlyContact } from '../utils/pubkey';
import { cn } from '../lib/utils';
import { ContactAvatar } from './ContactAvatar';
import { ContactStatusInfo } from './ContactStatusInfo';
import type { Channel, Contact, Conversation, PathDiscoveryResponse, RadioConfig } from '../types';
import { CONTACT_TYPE_ROOM } from '../types';
import { useRadioListsLock } from '../othex/networkApi'; // Othex
import { ChatSoundToggle } from '../othex/sound/ChatSoundToggle'; // Othex
import { useCopyWithFallback } from '../othex/chat/CopyFallback'; // Othex
import { SheetRow } from '../othex/chat/MessageActions'; // Othex
import { SwitchRow } from '../othex/ui'; // Othex
import { setSearchReturn, useSearchReturn } from '../othex/chat/search'; // Othex
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from './ui/sheet';

// Othex: one line for the name and status, then sound, favorite and one details
// button; keys, alerts, overrides, route tools and delete live in the details sheet.
const HEADER_BUTTON =
  'inline-flex h-11 w-11 flex-shrink-0 items-center justify-center rounded-othex transition-colors hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';

interface ChatHeaderProps {
  conversation: Conversation;
  contacts: Contact[];
  channels: Channel[];
  config: RadioConfig | null;
  notificationsSupported: boolean;
  notificationsEnabled: boolean;
  notificationsPermission: NotificationPermission | 'unsupported';
  onTrace: () => void;
  onPathDiscovery: (publicKey: string) => Promise<PathDiscoveryResponse>;
  onToggleNotifications: () => void;
  pushSupported?: boolean;
  pushSubscribed?: boolean;
  pushEnabledForConversation?: boolean;
  onTogglePush?: () => void;
  onOpenPushSettings?: () => void;
  onToggleFavorite: (type: 'channel' | 'contact', id: string) => void;
  onToggleMute?: (key: string) => void;
  onSetChannelFloodScopeOverride?: (key: string, floodScopeOverride: string) => void;
  onSetChannelPathHashModeOverride?: (key: string, pathHashModeOverride: number | null) => void;
  onDeleteChannel: (key: string) => void;
  onDeleteContact: (publicKey: string) => void;
  onOpenContactInfo?: (publicKey: string) => void;
  onOpenChannelInfo?: (channelKey: string) => void;
  /** Othex: back to the search results this conversation was opened from. */
  onBackToSearch?: () => void;
}

export function ChatHeader({
  conversation,
  contacts,
  channels,
  config,
  notificationsSupported,
  notificationsEnabled,
  notificationsPermission,
  onTrace,
  onPathDiscovery,
  onToggleNotifications,
  pushSupported,
  pushSubscribed,
  pushEnabledForConversation,
  onTogglePush,
  onOpenPushSettings,
  onToggleFavorite,
  onToggleMute,
  onSetChannelFloodScopeOverride,
  onSetChannelPathHashModeOverride,
  onDeleteChannel,
  onDeleteContact,
  onOpenContactInfo,
  onOpenChannelInfo,
  onBackToSearch,
}: ChatHeaderProps) {
  const [showKey, setShowKey] = useState(false);
  const [pathDiscoveryOpen, setPathDiscoveryOpen] = useState(false);
  const [channelOverrideOpen, setChannelOverrideOpen] = useState(false);
  const [pathHashModeOverrideOpen, setPathHashModeOverrideOpen] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const othexCopy = useCopyWithFallback(); // Othex: awaited copy + fallback
  // Othex: protected radio keeps its own contacts and channels; explain instead of acting.
  const othexListsLock = useRadioListsLock();
  const othexContactLocked = conversation.type === 'contact' && othexListsLock !== null;

  // Othex: offer the way back only on the conversation a search result opened.
  const searchReturn = useSearchReturn();
  const returnKey = `${conversation.type}:${conversation.id.toLowerCase()}`;
  const showBackToSearch = !!onBackToSearch && searchReturn === returnKey;
  useEffect(() => {
    if (searchReturn && searchReturn !== returnKey) setSearchReturn(null);
  }, [searchReturn, returnKey]);

  useEffect(() => {
    setShowKey(false);
    setPathDiscoveryOpen(false);
    setChannelOverrideOpen(false);
    setPathHashModeOverrideOpen(false);
    setDetailsOpen(false);
  }, [conversation.id]);

  const activeChannel =
    conversation.type === 'channel'
      ? channels.find((channel) => channel.key === conversation.id)
      : undefined;
  const activeFloodScopeOverride =
    conversation.type === 'channel' ? (activeChannel?.flood_scope_override ?? null) : null;
  const activeFloodScopeLabel = activeFloodScopeOverride
    ? stripRegionScopePrefix(activeFloodScopeOverride)
    : null;
  // Badge text: maps the raw override ("*", "#Region", null) to a friendly label
  // so the unscoped marker renders as "unscoped" instead of a bare "*".
  const activeFloodScopeBadge = floodScopeOverrideLabel(activeFloodScopeOverride);
  const activePathHashModeOverride =
    conversation.type === 'channel' ? (activeChannel?.path_hash_mode_override ?? null) : null;
  const showPathHashModeOverride =
    conversation.type === 'channel' &&
    onSetChannelPathHashModeOverride &&
    config?.path_hash_mode_supported;
  const isPrivateChannel = conversation.type === 'channel' && !activeChannel?.is_hashtag;
  const activeContact =
    conversation.type === 'contact'
      ? contacts.find((contact) => contact.public_key === conversation.id)
      : null;
  const activeContactIsRoomServer = activeContact?.type === CONTACT_TYPE_ROOM;
  const activeContactIsPrefixOnly = activeContact
    ? isPrefixOnlyContact(activeContact.public_key)
    : false;

  const titleClickable =
    (conversation.type === 'contact' && onOpenContactInfo) ||
    (conversation.type === 'channel' && onOpenChannelInfo);
  const isFav =
    conversation.type === 'contact'
      ? (activeContact?.favorite ?? false)
      : conversation.type === 'channel'
        ? (activeChannel?.favorite ?? false)
        : false;
  const favoriteTitle =
    conversation.type === 'contact'
      ? isFav
        ? 'Remove from favorites. Favorite contacts stay loaded on the radio for ACK support.'
        : 'Add to favorites. Favorite contacts stay loaded on the radio for ACK support.'
      : isFav
        ? 'Remove from favorites'
        : 'Add to favorites';

  const handleEditFloodScopeOverride = () => {
    if (conversation.type !== 'channel' || !onSetChannelFloodScopeOverride) return;
    if (othexListsLock) {
      toast(othexListsLock); // Othex
      return;
    }
    setChannelOverrideOpen(true);
  };

  const handleEditPathHashModeOverride = () => {
    if (conversation.type !== 'channel' || !onSetChannelPathHashModeOverride) return;
    if (othexListsLock) {
      toast(othexListsLock); // Othex
      return;
    }
    setPathHashModeOverrideOpen(true);
  };

  const handleOpenConversationInfo = () => {
    if (conversation.type === 'contact' && onOpenContactInfo) {
      onOpenContactInfo(conversation.id);
      return;
    }
    if (conversation.type === 'channel' && onOpenChannelInfo) {
      onOpenChannelInfo(conversation.id);
    }
  };

  const displayName =
    (conversation.type === 'channel' &&
    !conversation.name.startsWith('#') &&
    activeChannel?.is_hashtag
      ? '#'
      : '') + conversation.name;
  const keyText = conversation.type === 'channel' ? conversation.id.toLowerCase() : conversation.id;
  const showAlerts =
    (notificationsSupported ||
      (pushSupported && onTogglePush) ||
      (conversation.type === 'channel' && onToggleMute)) &&
    !activeContactIsRoomServer;
  const showContactTools = conversation.type === 'contact' && !activeContactIsRoomServer;
  const deletable = !(conversation.type === 'channel' && isPublicChannelKey(conversation.id));
  const muted = conversation.type === 'channel' && !!activeChannel?.muted;
  const alertsOn = notificationsEnabled || !!pushEnabledForConversation;

  const copyKey = async () => {
    if (await othexCopy.copy(conversation.id)) {
      toast.success(
        conversation.type === 'channel' ? 'Channel key copied!' : 'Contact key copied!'
      );
    }
  };

  const fromDetails = (open: () => void) => {
    setDetailsOpen(false);
    open();
  };

  return (
    <header className="conversation-header flex min-h-[56px] items-center gap-1 px-2 py-1 md:px-3">
      {showBackToSearch && (
        <button
          type="button"
          className={HEADER_BUTTON}
          onClick={onBackToSearch}
          title="Back to search results"
          aria-label="Back to search results"
        >
          <ArrowLeft className="h-5 w-5 text-[hsl(var(--accent-teal))]" aria-hidden="true" />
        </button>
      )}
      {conversation.type === 'contact' && onOpenContactInfo && (
        <button
          type="button"
          className="avatar-action-button flex h-11 w-11 flex-shrink-0 cursor-pointer items-center justify-center rounded-full border-none bg-transparent p-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => onOpenContactInfo(conversation.id)}
          title="View contact info"
          aria-label={`View info for ${conversation.name}`}
        >
          <ContactAvatar
            name={conversation.name}
            publicKey={conversation.id}
            size={36}
            contactType={activeContact?.type}
            clickable
          />
        </button>
      )}
      <span className="flex min-w-0 flex-1 flex-col pl-1">
        <span className="flex min-w-0 items-center gap-2">
          <h2 className="min-w-0 flex-shrink text-base font-medium">
            {titleClickable ? (
              <button
                type="button"
                className="flex min-h-11 max-w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-sm text-left transition-colors hover:text-[hsl(var(--accent-teal))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                aria-label={`View info for ${conversation.name}`}
                onClick={handleOpenConversationInfo}
              >
                <span className="truncate">{displayName}</span>
                <Info
                  className="h-3.5 w-3.5 flex-shrink-0 text-muted-foreground/80"
                  aria-hidden="true"
                />
              </button>
            ) : (
              <span className="block truncate">{displayName}</span>
            )}
          </h2>
          {muted && (
            <BellOff
              className="h-3.5 w-3.5 flex-shrink-0 text-muted-foreground"
              role="img"
              aria-label="Channel muted"
            />
          )}
          {alertsOn && !muted && (
            <Bell
              className="h-3.5 w-3.5 flex-shrink-0 text-[hsl(var(--accent-teal))]"
              role="img"
              aria-label="Notifications enabled"
            />
          )}
          {conversation.type === 'channel' && activeFloodScopeBadge && (
            <span
              className="flex min-w-0 flex-shrink items-center gap-1 text-[0.8125rem] text-[hsl(var(--region-override))]"
              title="Regional override"
            >
              <Globe2 className="h-3.5 w-3.5 flex-shrink-0" aria-hidden="true" />
              <span className="truncate">{activeFloodScopeBadge}</span>
            </span>
          )}
        </span>
        {conversation.type === 'contact' && activeContact && (
          <span className="block min-w-0 truncate text-[0.8125rem] text-muted-foreground">
            <ContactStatusInfo
              plain
              contact={activeContact}
              ourLat={config?.lat ?? null}
              ourLon={config?.lon ?? null}
            />
          </span>
        )}
      </span>
      <ChatSoundToggle conversation={conversation} /> {/* Othex: sound per conversation */}
      {(conversation.type === 'channel' || conversation.type === 'contact') && (
        <button
          type="button"
          className={HEADER_BUTTON}
          onClick={() =>
            onToggleFavorite(conversation.type as 'channel' | 'contact', conversation.id)
          }
          title={favoriteTitle}
          aria-label={isFav ? 'Remove from favorites' : 'Add to favorites'}
        >
          {isFav ? (
            <Star className="h-5 w-5 fill-current text-favorite" aria-hidden="true" />
          ) : (
            <Star className="h-5 w-5 text-muted-foreground" aria-hidden="true" />
          )}
        </button>
      )}
      <button
        type="button"
        className={HEADER_BUTTON}
        onClick={() => setDetailsOpen(true)}
        title="Conversation details"
        aria-label="Conversation details"
        aria-haspopup="dialog"
        aria-expanded={detailsOpen}
      >
        <MoreVertical className="h-5 w-5 text-muted-foreground" aria-hidden="true" />
      </button>
      <Sheet open={detailsOpen} onOpenChange={setDetailsOpen}>
        <SheetContent
          side="bottom"
          className="max-h-[85vh] overflow-y-auto rounded-t-othex border-0 bg-surface-1 p-0 md:bottom-6 md:left-1/2 md:right-auto md:w-[440px] md:-translate-x-1/2 md:rounded-othex"
          data-testid="chat-details-sheet"
        >
          <SheetHeader className="px-4 pb-1 pt-4 text-left">
            <SheetTitle className="truncate text-base font-medium">{displayName}</SheetTitle>
            <SheetDescription className="text-sm">
              {conversation.type === 'channel'
                ? 'Key, alerts and how this channel sends.'
                : activeContactIsRoomServer
                  ? 'Key and details for this room server.'
                  : 'Key, alerts and route tools for this contact.'}
            </SheetDescription>
          </SheetHeader>
          <div className="flex flex-col gap-1 px-2 pb-4">
            {titleClickable && (
              <SheetRow
                icon={<Info className="h-5 w-5" />}
                label={conversation.type === 'channel' ? 'Channel info' : 'Contact info'}
                hint={
                  conversation.type === 'channel'
                    ? 'Activity and who posts here'
                    : 'Last heard, route and location'
                }
                onClick={() => fromDetails(handleOpenConversationInfo)}
              />
            )}
            <div className="flex min-h-[56px] items-center gap-3 rounded-othex px-3 py-2">
              <KeyRound className="h-5 w-5 flex-shrink-0 text-muted-foreground" aria-hidden />
              <span className="flex min-w-0 flex-1 flex-col">
                <span className="text-base text-foreground">
                  {conversation.type === 'channel' ? 'Channel key' : 'Contact key'}
                </span>
                {isPrivateChannel && !showKey ? (
                  <span className="text-sm text-muted-foreground">
                    Anyone with this key can read the channel.
                  </span>
                ) : (
                  <button
                    type="button"
                    className="min-h-11 break-all rounded-sm text-left font-mono text-sm text-muted-foreground transition-colors hover:text-[hsl(var(--accent-teal))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    onClick={() => void copyKey()}
                    title="Tap to copy"
                    aria-label={
                      conversation.type === 'channel' ? 'Copy channel key' : 'Copy contact key'
                    }
                  >
                    {keyText}
                  </button>
                )}
              </span>
              {isPrivateChannel && !showKey && (
                <button
                  type="button"
                  className="h-11 flex-shrink-0 rounded-othex px-3 text-sm text-[hsl(var(--accent-teal))] hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  onClick={() => setShowKey(true)}
                  title="Reveal channel key"
                >
                  Show Key
                </button>
              )}
            </div>

            {showAlerts && (
              <div className="flex flex-col px-3 pt-2">
                <span className="text-[0.8125rem] text-faint">Alerts</span>
                {conversation.type === 'channel' && onToggleMute && (
                  <SwitchRow
                    name="Mute channel"
                    hint="Hide unread counts and suppress all notifications"
                    checked={muted}
                    onCheckedChange={() => onToggleMute(conversation.id)}
                  />
                )}
                {notificationsSupported && (
                  <SwitchRow
                    name="Desktop notifications (legacy)"
                    hint={
                      notificationsPermission === 'denied'
                        ? 'Blocked by the browser. Check the site permissions.'
                        : 'Alerts while this tab is open'
                    }
                    checked={notificationsEnabled}
                    disabled={notificationsPermission === 'denied'}
                    onCheckedChange={() => onToggleNotifications()}
                  />
                )}
                {pushSupported && onTogglePush && (
                  <>
                    <SwitchRow
                      name="Web Push (beta testing)"
                      hint={
                        pushSubscribed
                          ? 'Alerts even when the browser is closed'
                          : 'Alerts even when the browser is closed. Needs HTTPS.'
                      }
                      checked={!!pushEnabledForConversation}
                      onCheckedChange={() => onTogglePush()}
                    />
                    <span className="pb-1 text-xs text-muted-foreground">
                      Alerts need a trusted HTTPS connection; a self-signed certificate may not be
                      enough.
                      {onOpenPushSettings && (
                        <>
                          {' '}
                          Manage devices in{' '}
                          <button
                            type="button"
                            onClick={() => fromDetails(onOpenPushSettings)}
                            className="text-[hsl(var(--accent-teal))] hover:underline focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                          >
                            Settings &rarr; Local
                          </button>
                          .
                        </>
                      )}
                    </span>
                  </>
                )}
              </div>
            )}

            {conversation.type === 'channel' && onSetChannelFloodScopeOverride && (
              <SheetRow
                icon={
                  <Globe2
                    className={cn(
                      'h-5 w-5',
                      activeFloodScopeLabel && 'text-[hsl(var(--region-override))]'
                    )}
                  />
                }
                label="Regional override"
                hint={activeFloodScopeBadge ?? "None. Sends with the radio's region."}
                title="Set regional override"
                ariaLabel="Set regional override"
                disabled={!!othexListsLock}
                onClick={() => fromDetails(handleEditFloodScopeOverride)}
              />
            )}
            {showPathHashModeOverride && (
              <SheetRow
                icon={
                  <ChevronsLeftRight
                    className={cn(
                      'h-5 w-5',
                      activePathHashModeOverride != null && 'text-[hsl(var(--accent-teal))]'
                    )}
                  />
                }
                label="Path hop width override"
                hint={
                  activePathHashModeOverride != null
                    ? `${activePathHashModeOverride + 1}-byte hop identifiers`
                    : 'Radio default'
                }
                title="Set path hop width override"
                ariaLabel="Set path hop width override"
                disabled={!!othexListsLock}
                onClick={() => fromDetails(handleEditPathHashModeOverride)}
              />
            )}
            {showContactTools && (
              <>
                <SheetRow
                  icon={<Route className="h-5 w-5" />}
                  label="Path Discovery"
                  hint={
                    activeContactIsPrefixOnly
                      ? 'Needs the full contact key first'
                      : 'Send a probe and see the routes there and back'
                  }
                  disabled={activeContactIsPrefixOnly}
                  onClick={() => {
                    if (!activeContactIsPrefixOnly) fromDetails(() => setPathDiscoveryOpen(true));
                  }}
                />
                <SheetRow
                  icon={<DirectTraceIcon className="h-5 w-5" />}
                  label="Direct Trace"
                  hint={
                    activeContactIsPrefixOnly
                      ? 'Needs the full contact key first'
                      : 'Trace to this contact and show the signal out and back'
                  }
                  disabled={activeContactIsPrefixOnly}
                  onClick={() => {
                    if (!activeContactIsPrefixOnly) fromDetails(onTrace);
                  }}
                />
              </>
            )}
            {deletable && (
              <SheetRow
                icon={<Trash2 className="h-5 w-5" />}
                tone="destructive"
                label={conversation.type === 'channel' ? 'Delete channel' : 'Delete contact'}
                hint={othexContactLocked ? othexListsLock : 'Asks first. Message history is kept.'}
                disabled={othexContactLocked}
                onClick={() => {
                  if (conversation.type === 'channel') {
                    fromDetails(() => onDeleteChannel(conversation.id));
                  } else if (othexListsLock) {
                    toast(othexListsLock); // Othex: protected radio keeps its contacts
                  } else {
                    fromDetails(() => onDeleteContact(conversation.id));
                  }
                }}
              />
            )}
          </div>
        </SheetContent>
      </Sheet>
      {othexCopy.fallback}
      {conversation.type === 'contact' && activeContact && (
        <ContactPathDiscoveryModal
          open={pathDiscoveryOpen}
          onClose={() => setPathDiscoveryOpen(false)}
          contact={activeContact}
          contacts={contacts}
          radioName={config?.name ?? null}
          onDiscover={onPathDiscovery}
        />
      )}
      {conversation.type === 'channel' && onSetChannelFloodScopeOverride && (
        <ChannelFloodScopeOverrideModal
          open={channelOverrideOpen}
          onClose={() => setChannelOverrideOpen(false)}
          roomName={conversation.name}
          currentOverride={activeFloodScopeOverride}
          onSetOverride={(value) => onSetChannelFloodScopeOverride(conversation.id, value)}
        />
      )}
      {showPathHashModeOverride && (
        <ChannelPathHashModeOverrideModal
          open={pathHashModeOverrideOpen}
          onClose={() => setPathHashModeOverrideOpen(false)}
          channelName={conversation.name}
          currentOverride={activePathHashModeOverride}
          radioDefault={config?.path_hash_mode ?? 0}
          onSetOverride={(value) => onSetChannelPathHashModeOverride(conversation.id, value)}
        />
      )}
    </header>
  );
}

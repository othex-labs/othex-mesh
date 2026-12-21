import { useEffect, useRef, useState, type ReactNode } from 'react';
import { ArrowLeft, Dice5, Hash, KeyRound, ListPlus, UserPlus } from 'lucide-react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from './ui/dialog';
import { Tabs, TabsContent, TabsList, TabsTrigger } from './ui/tabs';
import { Input } from './ui/input';
import { Label } from './ui/label';
import { Checkbox } from './ui/checkbox';
// Othex: "Also put it on the radio" (protected radio)
import { othexArmPutOnRadio, OthexPutOnRadioOption } from '../othex/channelRadio';
import { Button } from './ui/button';
import { toast } from './ui/sonner';
// Othex: on small screens, three stacked choices first, then the form.
import { SheetRow } from '../othex/chat/MessageActions';
import { useSmallScreen } from '../othex/chat/smallScreen';

const OTHEX_CHOICES: { tab: Tab; label: string; hint: string; icon: ReactNode }[] = [
  {
    tab: 'hashtag',
    label: 'Hashtag channel',
    hint: 'Join a public channel by its name',
    icon: <Hash className="h-5 w-5" />,
  },
  {
    tab: 'new-channel',
    label: 'Private channel',
    hint: 'Make or join one with a shared key',
    icon: <KeyRound className="h-5 w-5" />,
  },
  {
    tab: 'new-contact',
    label: 'Contact',
    hint: 'Add someone by their public key',
    icon: <UserPlus className="h-5 w-5" />,
  },
];
const OTHEX_PRIMARY =
  'bg-[hsl(var(--othex-button))] text-[hsl(var(--othex-button-foreground))] hover:bg-[hsl(var(--othex-button-hover))]';

type Tab = 'new-contact' | 'new-channel' | 'hashtag' | 'bulk-hashtag';

interface BulkParseResult {
  channelNames: string[];
  invalidNames: string[];
}

interface NewMessageModalProps {
  open: boolean;
  undecryptedCount: number;
  showBulkAddChannelTab?: boolean;
  prefillRequest?: {
    tab: 'hashtag';
    hashtagName: string;
    nonce: number;
  } | null;
  onClose: () => void;
  onCreateContact: (
    name: string,
    publicKey: string,
    tryHistorical: boolean,
    type?: number
  ) => Promise<void>;
  onCreateChannel: (name: string, key: string, tryHistorical: boolean) => Promise<void>;
  onCreateHashtagChannel: (name: string, tryHistorical: boolean) => Promise<void>;
  onBulkAddHashtagChannels: (channelNames: string[], tryHistorical: boolean) => Promise<void>;
}

function validateHashtagName(channelName: string, permitExtended: boolean): string | null {
  if (!channelName) {
    return 'Channel name is required';
  }
  // The on-radio channel name field holds 32 UTF-8 bytes including the leading '#'.
  if (new TextEncoder().encode(`#${channelName}`).length > 32) {
    return 'Channel name is too long (max 32 bytes including #)';
  }
  if (permitExtended) {
    // Hashed verbatim, matching meshcore_py / meshcore-cli / meshcore.js — any character
    // (capitals, whitespace, '&', accents, …) yields a valid SHA256-derived key.
    return null;
  }
  if (!/^[a-zA-Z0-9]+(-[a-zA-Z0-9]+)*$/.test(channelName)) {
    return 'Use letters, numbers, and single dashes (no leading/trailing dashes)';
  }
  return null;
}

function parseBulkHashtagNames(rawText: string, permitExtended: boolean): BulkParseResult {
  // When extended names are permitted, whitespace can be part of a name, so split on
  // newlines/commas only. Otherwise keep the whitespace-delimited behavior.
  const tokens = rawText
    .split(permitExtended ? /[\n,]+/ : /[\s,]+/)
    .map((token) => token.trim())
    .filter(Boolean);

  const invalidNames: string[] = [];
  const channelNames: string[] = [];
  const seen = new Set<string>();

  for (const token of tokens) {
    const stripped = token.replace(/^#+/, '');
    const validationError = validateHashtagName(stripped, permitExtended);
    if (validationError) {
      invalidNames.push(token);
      continue;
    }

    const normalized = permitExtended ? stripped : stripped.toLowerCase();
    const channelName = `#${normalized}`;
    if (seen.has(channelName)) {
      continue;
    }
    seen.add(channelName);
    channelNames.push(channelName);
  }

  return { channelNames, invalidNames };
}

export function NewMessageModal({
  open,
  undecryptedCount,
  showBulkAddChannelTab = false,
  prefillRequest = null,
  onClose,
  onCreateContact,
  onCreateChannel,
  onCreateHashtagChannel,
  onBulkAddHashtagChannels,
}: NewMessageModalProps) {
  const [tab, setTab] = useState<Tab>('new-contact');
  const [name, setName] = useState('');
  const [contactType, setContactType] = useState(1);
  const [contactKey, setContactKey] = useState('');
  const [channelKey, setChannelKey] = useState('');
  const [bulkChannelText, setBulkChannelText] = useState('');
  const [tryHistorical, setTryHistorical] = useState(false);
  const [permitExtended, setPermitExtended] = useState(false);
  const [othexPutOnRadio, setOthexPutOnRadio] = useState(false); // Othex
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const small = useSmallScreen(); // Othex
  const [choosing, setChoosing] = useState(true); // Othex: small screens pick first
  const hashtagInputRef = useRef<HTMLInputElement>(null);
  const bulkTextareaRef = useRef<HTMLTextAreaElement>(null);

  const resetForm = () => {
    setName('');
    setContactType(1);
    setContactKey('');
    setChannelKey('');
    setBulkChannelText('');
    setTryHistorical(false);
    setPermitExtended(false);
    setOthexPutOnRadio(false); // Othex
    setError('');
  };

  useEffect(() => {
    if (!open) {
      return;
    }

    setChoosing(!prefillRequest && !showBulkAddChannelTab); // Othex
    if (prefillRequest) {
      setTab(prefillRequest.tab);
      setName(prefillRequest.hashtagName);
      setContactKey('');
      setChannelKey('');
      setBulkChannelText('');
      setTryHistorical(false);
      setPermitExtended(false);
      setError('');
      setLoading(false);
      requestAnimationFrame(() => {
        hashtagInputRef.current?.focus();
      });
      return;
    }

    if (showBulkAddChannelTab) {
      setTab('bulk-hashtag');
      setName('');
      setContactKey('');
      setChannelKey('');
      setBulkChannelText('');
      setTryHistorical(false);
      setPermitExtended(false);
      setError('');
      setLoading(false);
      requestAnimationFrame(() => {
        bulkTextareaRef.current?.focus();
      });
      return;
    }

    setTab('new-contact');
  }, [open, prefillRequest, showBulkAddChannelTab]);

  const handleCreate = async () => {
    setError('');
    setLoading(true);

    try {
      if (tab === 'new-contact') {
        if (!name.trim() || !contactKey.trim()) {
          setError('Name and public key are required');
          return;
        }
        await onCreateContact(name.trim(), contactKey.trim(), tryHistorical, contactType);
      } else if (tab === 'new-channel') {
        if (!name.trim() || !channelKey.trim()) {
          setError('Channel name and key are required');
          return;
        }
        // Othex: "#name" would become a hashtag channel and drop this key.
        if (name.trim().startsWith('#')) {
          setError(
            'A private channel name cannot start with #. Use the Hashtag tab for a # channel.'
          );
          return;
        }
        othexArmPutOnRadio(othexPutOnRadio); // Othex
        await onCreateChannel(name.trim(), channelKey.trim(), tryHistorical);
      } else if (tab === 'hashtag') {
        const channelName = name.trim();
        const validationError = validateHashtagName(channelName, permitExtended);
        if (validationError) {
          setError(validationError);
          return;
        }
        const normalizedName = permitExtended ? channelName : channelName.toLowerCase();
        othexArmPutOnRadio(othexPutOnRadio); // Othex
        await onCreateHashtagChannel(`#${normalizedName}`, tryHistorical);
      } else {
        const { channelNames, invalidNames } = parseBulkHashtagNames(
          bulkChannelText,
          permitExtended
        );
        if (channelNames.length === 0) {
          setError('Enter at least one valid channel name');
          return;
        }
        if (invalidNames.length > 0) {
          setError(`Invalid channel names: ${invalidNames.join(', ')}`);
          return;
        }
        await onBulkAddHashtagChannels(channelNames, tryHistorical);
      }

      resetForm();
      onClose();
    } catch (err) {
      toast.error('Failed to create conversation', {
        description: err instanceof Error ? err.message : undefined,
      });
      setError(err instanceof Error ? err.message : 'Failed to create');
    } finally {
      othexArmPutOnRadio(false); // Othex
      setLoading(false);
    }
  };

  const handleCreateAndAddAnother = async () => {
    setError('');
    const channelName = name.trim();
    const validationError = validateHashtagName(channelName, permitExtended);
    if (validationError) {
      setError(validationError);
      return;
    }

    setLoading(true);
    try {
      const normalizedName = permitExtended ? channelName : channelName.toLowerCase();
      othexArmPutOnRadio(othexPutOnRadio); // Othex
      await onCreateHashtagChannel(`#${normalizedName}`, tryHistorical);
      setName('');
      hashtagInputRef.current?.focus();
    } catch (err) {
      toast.error('Failed to create conversation', {
        description: err instanceof Error ? err.message : undefined,
      });
      setError(err instanceof Error ? err.message : 'Failed to create');
    } finally {
      othexArmPutOnRadio(false); // Othex
      setLoading(false);
    }
  };

  const showHistoricalOption = undecryptedCount > 0;

  return (
    <Dialog
      open={open}
      onOpenChange={(isOpen) => {
        if (!isOpen) {
          resetForm();
          onClose();
        }
      }}
    >
      <DialogContent className="sm:max-w-[560px]">
        <DialogHeader>
          <DialogTitle className="font-medium">New conversation</DialogTitle>
          <DialogDescription className="sr-only">
            {tab === 'new-contact' && 'Add a new contact by entering their name and public key'}
            {tab === 'new-channel' && 'Create a private channel with a shared encryption key'}
            {tab === 'hashtag' && 'Join a public hashtag channel'}
            {tab === 'bulk-hashtag' && 'Paste multiple hashtag channels to add them in one batch'}
          </DialogDescription>
        </DialogHeader>

        {small && choosing ? (
          <div className="-mx-2 flex flex-col gap-1" data-testid="new-conversation-choices">
            {OTHEX_CHOICES.map((c) => (
              <SheetRow
                key={c.tab}
                icon={c.icon}
                label={c.label}
                hint={c.hint}
                onClick={() => {
                  setTab(c.tab);
                  resetForm();
                  setChoosing(false);
                }}
              />
            ))}
            {showBulkAddChannelTab && (
              <SheetRow
                icon={<ListPlus className="h-5 w-5" />}
                label="Bulk add channels"
                hint="Paste a list of channel names"
                onClick={() => {
                  setTab('bulk-hashtag');
                  resetForm();
                  setChoosing(false);
                }}
              />
            )}
          </div>
        ) : (
          <>
            {small && (
              <button
                type="button"
                className="-ml-2 flex h-11 items-center gap-2 self-start rounded-othex px-2 text-sm text-[hsl(var(--accent-teal))] hover:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                onClick={() => {
                  resetForm();
                  setChoosing(true);
                }}
              >
                <ArrowLeft className="h-4 w-4" aria-hidden="true" />
                Other choices
              </button>
            )}
            <Tabs
              value={tab}
              onValueChange={(value) => {
                setTab(value as Tab);
                resetForm();
              }}
              className="w-full"
            >
              <TabsList
                className={
                  (showBulkAddChannelTab ? 'grid w-full grid-cols-4' : 'grid w-full grid-cols-3') +
                  (small ? ' sr-only' : '') /* Othex: the choices list replaces tabs */
                }
              >
                <TabsTrigger value="new-contact">Contact</TabsTrigger>
                <TabsTrigger value="new-channel">Private Channel</TabsTrigger>
                <TabsTrigger value="hashtag">Hashtag Channel</TabsTrigger>
                {showBulkAddChannelTab && (
                  <TabsTrigger value="bulk-hashtag">Bulk Add Channel</TabsTrigger>
                )}
              </TabsList>

              <TabsContent value="new-contact" className="mt-4 space-y-4">
                <div className="space-y-2">
                  <Label htmlFor="contact-name">Name</Label>
                  <Input
                    id="contact-name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Contact name"
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="contact-key">Public Key</Label>
                  <Input
                    id="contact-key"
                    value={contactKey}
                    onChange={(e) => setContactKey(e.target.value)}
                    placeholder="64-character hex public key"
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="contact-type">Type</Label>
                  <select
                    id="contact-type"
                    value={contactType}
                    onChange={(e) => setContactType(Number(e.target.value))}
                    className="block h-11 w-full rounded-md border border-input bg-background px-3 text-sm shadow-sm"
                  >
                    <option value={1}>Client</option>
                    <option value={2}>Repeater</option>
                    <option value={3}>Room Server</option>
                  </select>
                </div>
              </TabsContent>

              <TabsContent value="new-channel" className="mt-4 space-y-4">
                <div className="space-y-2">
                  <Label htmlFor="channel-name">Channel Name</Label>
                  <Input
                    id="channel-name"
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="Channel name"
                  />
                </div>
                <div className="space-y-2">
                  <Label htmlFor="channel-key">Channel Key</Label>
                  <div className="flex gap-2">
                    <Input
                      id="channel-key"
                      value={channelKey}
                      onChange={(e) => setChannelKey(e.target.value)}
                      placeholder="Pre-shared key (hex)"
                      className="flex-1"
                    />
                    <Button
                      type="button"
                      variant="outline"
                      size="icon"
                      onClick={() => {
                        const bytes = new Uint8Array(16);
                        crypto.getRandomValues(bytes);
                        const hex = Array.from(bytes)
                          .map((byte) => byte.toString(16).padStart(2, '0'))
                          .join('');
                        setChannelKey(hex);
                      }}
                      title="Generate random key"
                      aria-label="Generate random key"
                    >
                      <Dice5 className="h-4 w-4" aria-hidden="true" />
                    </Button>
                  </div>
                </div>
              </TabsContent>

              <TabsContent value="hashtag" className="mt-4">
                <div className="space-y-2">
                  <Label htmlFor="hashtag-name">Hashtag Channel</Label>
                  <div className="flex items-center gap-1">
                    <span className="text-sm text-muted-foreground">#</span>
                    <Input
                      ref={hashtagInputRef}
                      id="hashtag-name"
                      value={name}
                      onChange={(e) => setName(e.target.value)}
                      placeholder="channel-name"
                      className="flex-1"
                    />
                  </div>
                </div>
                <div className="mt-3 space-y-1">
                  <label className="flex cursor-pointer items-center gap-3">
                    <input
                      type="checkbox"
                      checked={permitExtended}
                      onChange={(e) => setPermitExtended(e.target.checked)}
                      className="h-4 w-4 rounded border-input accent-primary"
                    />
                    <span className="text-sm">
                      Permit capitals, whitespace, and extended characters
                    </span>
                  </label>
                  <p className="pl-7 text-xs text-muted-foreground">
                    Off normalizes to lowercase letters, numbers, and dashes. On hashes the name
                    exactly as typed — matches other MeshCore clients and lets you join channels
                    with capitals, spaces, or symbols like &amp;.
                  </p>
                </div>
              </TabsContent>

              {showBulkAddChannelTab && (
                <TabsContent value="bulk-hashtag" className="mt-4 space-y-4">
                  <div className="space-y-2">
                    <Label htmlFor="bulk-hashtag-names">Bulk Add Channel</Label>
                    <textarea
                      ref={bulkTextareaRef}
                      id="bulk-hashtag-names"
                      aria-label="Bulk channel names"
                      value={bulkChannelText}
                      onChange={(e) => setBulkChannelText(e.target.value)}
                      placeholder={'#ops\nmesh-chat\nanother-channel'}
                      className="min-h-48 w-full rounded-md border border-input bg-background px-3 py-2 text-sm shadow-sm outline-none transition-colors placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
                    />
                    <p className="text-xs text-muted-foreground">
                      {permitExtended
                        ? 'One channel name per line (or comma-separated); spaces are kept as part of the name. Leading # marks are stripped automatically.'
                        : 'Paste channel names separated by lines, spaces, or commas. Leading # marks are stripped automatically.'}
                    </p>
                  </div>
                  <div className="space-y-1">
                    <label className="flex cursor-pointer items-center gap-3">
                      <input
                        type="checkbox"
                        checked={permitExtended}
                        onChange={(e) => setPermitExtended(e.target.checked)}
                        className="h-4 w-4 rounded border-input accent-primary"
                      />
                      <span className="text-sm">
                        Permit capitals, whitespace, and extended characters
                      </span>
                    </label>
                    <p className="pl-7 text-xs text-muted-foreground">
                      Off normalizes to lowercase letters, numbers, and dashes. On hashes each name
                      exactly as typed — matches other MeshCore clients and lets you join channels
                      with capitals, spaces, or symbols like &amp;.
                    </p>
                  </div>
                </TabsContent>
              )}
            </Tabs>

            {showHistoricalOption && (
              <div className="space-y-1">
                <div className="flex items-center justify-end space-x-2">
                  <Label
                    htmlFor="try-historical"
                    className="cursor-pointer text-sm text-muted-foreground"
                  >
                    Try decrypting {undecryptedCount.toLocaleString()} stored packet
                    {undecryptedCount !== 1 ? 's' : ''}
                  </Label>
                  <Checkbox
                    id="try-historical"
                    checked={tryHistorical}
                    onCheckedChange={(checked) => setTryHistorical(checked === true)}
                  />
                </div>
                {tryHistorical && (
                  <p className="text-right text-xs text-muted-foreground">
                    Messages will stream in as they decrypt in the background
                  </p>
                )}
              </div>
            )}

            {/* Othex: also put the new channel on the radio (asks first) */}
            <OthexPutOnRadioOption
              tab={tab}
              checked={othexPutOnRadio}
              onCheckedChange={setOthexPutOnRadio}
            />

            {error && (
              <div className="text-sm text-destructive" role="alert">
                {error}
              </div>
            )}

            <DialogFooter className="gap-2">
              <Button
                variant="ghost"
                className="h-11"
                onClick={() => {
                  resetForm();
                  onClose();
                }}
              >
                Cancel
              </Button>
              {tab === 'hashtag' && (
                <Button
                  variant="ghost"
                  className="h-11"
                  onClick={handleCreateAndAddAnother}
                  disabled={loading}
                >
                  {loading ? 'Creating...' : 'Create & Add Another'}
                </Button>
              )}
              <Button className={`h-11 ${OTHEX_PRIMARY}`} onClick={handleCreate} disabled={loading}>
                {loading
                  ? tab === 'bulk-hashtag'
                    ? 'Adding...'
                    : 'Creating...'
                  : tab === 'bulk-hashtag'
                    ? 'Add Channels'
                    : 'Create'}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

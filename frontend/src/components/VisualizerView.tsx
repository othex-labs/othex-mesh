import { useCallback, useEffect, useRef, useState } from 'react';
import { Maximize2, Minimize2 } from 'lucide-react';
import type { Channel, Contact, RawPacket, RadioConfig } from '../types';
import { PacketVisualizer3D } from './PacketVisualizer3D';
import { RawPacketList } from './RawPacketList';
import { RawPacketInspectorDialog } from './RawPacketDetailModal';
import { Tabs, TabsContent, TabsList, TabsTrigger } from './ui/tabs';
import { cn } from '@/lib/utils';
import { getVisualizerSettings, saveVisualizerSettings } from '../utils/visualizerSettings';
import { useRawPackets } from '../stores/rawPacketStore';

interface VisualizerViewProps {
  contacts: Contact[];
  channels: Channel[];
  config: RadioConfig | null;
}

export function VisualizerView({ contacts, channels, config }: VisualizerViewProps) {
  const packets = useRawPackets();
  const [fullScreen, setFullScreen] = useState(() => getVisualizerSettings().hidePacketFeed);
  const [paneFullScreen, setPaneFullScreen] = useState(false);
  const canFullScreen = typeof document !== 'undefined' && document.fullscreenEnabled !== false;
  const [selectedPacket, setSelectedPacket] = useState<RawPacket | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);

  // Persist packet feed visibility to localStorage
  useEffect(() => {
    const current = getVisualizerSettings();
    if (current.hidePacketFeed !== fullScreen) {
      saveVisualizerSettings({ ...current, hidePacketFeed: fullScreen });
    }
  }, [fullScreen]);

  // Sync state when browser exits fullscreen (Escape, F11, etc.)
  useEffect(() => {
    const handler = () => {
      if (!document.fullscreenElement) setPaneFullScreen(false);
    };
    document.addEventListener('fullscreenchange', handler);
    return () => document.removeEventListener('fullscreenchange', handler);
  }, []);

  const toggleFullScreen = useCallback(() => {
    if (!document.fullscreenElement) {
      // Othex: some small-screen browsers have no element fullscreen
      if (!containerRef.current?.requestFullscreen) return;
      void containerRef.current.requestFullscreen()?.catch?.(() => setPaneFullScreen(false));
      setPaneFullScreen(true);
    } else {
      document.exitFullscreen();
      // State synced via fullscreenchange handler
    }
  }, []);

  return (
    <div ref={containerRef} className="flex flex-col h-full bg-background">
      {/* Header */}
      <div
        className="flex justify-between items-center px-4 py-3 font-medium text-lg"
        data-testid="visualizer-header"
      >
        <span>{paneFullScreen ? 'Othex Mesh visualizer' : 'Mesh visualizer'}</span>
        {/* Othex: on every screen size where the browser can do it */}
        {canFullScreen && (
          <button
            className="inline-flex min-h-[44px] min-w-[44px] items-center justify-center rounded-md p-1.5 text-muted-foreground hover:text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            onClick={toggleFullScreen}
            title={paneFullScreen ? 'Exit fullscreen' : 'Fullscreen'}
            aria-label={paneFullScreen ? 'Exit fullscreen' : 'Enter fullscreen'}
          >
            {paneFullScreen ? <Minimize2 size={18} /> : <Maximize2 size={18} />}
          </button>
        )}
      </div>

      {/* Mobile: Tabbed interface (Othex: up to 1023 px, where a split leaves the 3D view too narrow) */}
      <div className="flex-1 overflow-hidden lg:hidden">
        <Tabs defaultValue="visualizer" className="h-full flex flex-col">
          {/* Othex 1.2.0: 44 px tabs here only (tabs.tsx is shared) */}
          <TabsList className="mx-4 mt-2 grid h-auto grid-cols-2">
            <TabsTrigger value="visualizer" className="min-h-[44px] font-normal">
              Visualizer
            </TabsTrigger>
            <TabsTrigger value="packets" className="min-h-[44px] font-normal">
              Packets
            </TabsTrigger>
          </TabsList>
          <TabsContent value="visualizer" className="flex-1 m-0 overflow-hidden">
            <PacketVisualizer3D packets={packets} contacts={contacts} config={config} />
          </TabsContent>
          <TabsContent value="packets" className="flex-1 m-0 overflow-hidden">
            <RawPacketList
              packets={packets}
              channels={channels}
              onPacketClick={setSelectedPacket}
            />
          </TabsContent>
        </Tabs>
      </div>

      {/* Desktop: Split screen (or full screen if toggled) */}
      <div className="hidden lg:flex flex-1 overflow-hidden">
        {/* Visualizer panel */}
        {/* Othex 1.2.0: no divider line */}
        <div className="min-w-0 flex-1 overflow-hidden transition-all duration-200">
          <PacketVisualizer3D
            packets={packets}
            contacts={contacts}
            config={config}
            fullScreen={fullScreen}
            onFullScreenChange={setFullScreen}
          />
        </div>

        {/* Packet feed panel - hidden when full screen */}
        <div
          className={cn(
            'shrink-0 overflow-hidden transition-all duration-200',
            // Othex 1.2.0: about 38% of the width, 320 to 560 px, instead of jumping 384 -> 608
            fullScreen ? 'w-0' : 'w-[clamp(320px,38%,560px)]'
          )}
          data-testid="viz-packet-pane"
        >
          <div className="h-full flex flex-col">
            <div className="px-3 py-2 text-sm text-muted-foreground">Packets</div>
            <div className="flex-1 overflow-hidden">
              <RawPacketList
                packets={packets}
                channels={channels}
                onPacketClick={setSelectedPacket}
              />
            </div>
          </div>
        </div>
      </div>

      {/* While natively fullscreened, portal into the fullscreen element so the
          dialog stays visible; otherwise keep the default document.body target. */}
      <RawPacketInspectorDialog
        open={selectedPacket !== null}
        onOpenChange={(isOpen) => !isOpen && setSelectedPacket(null)}
        channels={channels}
        container={paneFullScreen ? containerRef.current : undefined}
        source={
          selectedPacket
            ? { kind: 'packet', packet: selectedPacket }
            : { kind: 'loading', message: 'Loading packet...' }
        }
        title="Packet Details"
        description="Detailed byte and field breakdown for the selected raw packet."
      />
    </div>
  );
}

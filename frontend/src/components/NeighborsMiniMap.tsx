import { useEffect } from 'react';
import { MapContainer, TileLayer, CircleMarker, Popup, Polyline, useMap } from 'react-leaflet';
import 'leaflet/dist/leaflet.css';

import { QUALITY_COLORS, snrQuality } from '@/othex/format';
import { MAP_CONTROL_CSS } from './mapControlCss';

/** Watches the map container for size changes and tells Leaflet to re-tile. */
function InvalidateOnResize() {
  const map = useMap();
  useEffect(() => {
    const container = map.getContainer();
    const ro = new ResizeObserver(() => {
      map.invalidateSize();
    });
    ro.observe(container);
    return () => ro.disconnect();
  }, [map]);
  return null;
}

export interface Neighbor {
  lat: number | null;
  lon: number | null;
  name: string | null;
  pubkey_prefix: string;
  snr: number;
  /** Full public key when known; popups then offer the node's own actions. */
  public_key?: string | null;
}

interface Props {
  neighbors: Neighbor[];
  radioLat?: number | null;
  radioLon?: number | null;
  radioName?: string | null;
  /** Optional: popups of identified neighbors get "Open node". */
  onOpenNode?: (publicKey: string) => void;
  /** Optional: popups of identified neighbors get "Show on map". */
  onShowOnMap?: (publicKey: string) => void;
  ariaLabel?: string;
}

const POPUP_BUTTON =
  'inline-flex min-h-11 items-center rounded-md bg-primary px-3 text-sm text-primary-foreground hover:bg-primary/90';

/** A neighbor's popup: its name, plus node actions when the full key is known. */
export function NeighborPopup({
  neighbor,
  onOpenNode,
  onShowOnMap,
}: {
  neighbor: Neighbor;
  onOpenNode?: (publicKey: string) => void;
  onShowOnMap?: (publicKey: string) => void;
}) {
  const key = neighbor.public_key && neighbor.public_key.length === 64 ? neighbor.public_key : null;
  return (
    <span className="flex flex-col gap-2">
      <span className="text-sm">{neighbor.name || neighbor.pubkey_prefix}</span>
      {key && (onOpenNode || onShowOnMap) ? (
        <span className="flex flex-wrap gap-2">
          {onOpenNode ? (
            <button type="button" className={POPUP_BUTTON} onClick={() => onOpenNode(key)}>
              Open node
            </button>
          ) : null}
          {onShowOnMap ? (
            <button type="button" className={POPUP_BUTTON} onClick={() => onShowOnMap(key)}>
              Show on map
            </button>
          ) : null}
        </span>
      ) : null}
    </span>
  );
}

export function NeighborsMiniMap({
  neighbors,
  radioLat,
  radioLon,
  radioName,
  onOpenNode,
  onShowOnMap,
  ariaLabel = 'Map showing repeater neighbor locations',
}: Props) {
  const valid = neighbors.filter(
    (n): n is Neighbor & { lat: number; lon: number } => n.lat != null && n.lon != null
  );

  const hasRadio = radioLat != null && radioLon != null && !(radioLat === 0 && radioLon === 0);

  if (valid.length === 0 && !hasRadio) return null;

  // Center on radio if available, otherwise first neighbor
  const center: [number, number] = hasRadio ? [radioLat!, radioLon!] : [valid[0].lat, valid[0].lon];

  return (
    <div
      className="ox-map min-h-48 flex-1 rounded overflow-hidden"
      role={onOpenNode || onShowOnMap ? 'region' : 'img'}
      aria-label={ariaLabel}
    >
      <style>{MAP_CONTROL_CSS}</style>
      <MapContainer
        center={center}
        zoom={10}
        className="h-full w-full"
        style={{ background: '#1a1a2e' }}
      >
        <InvalidateOnResize />
        <TileLayer
          attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>'
          url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
        />
        {/* Dotted lines from radio to each neighbor */}
        {hasRadio &&
          valid.map((n, i) => (
            <Polyline
              key={`line-${i}`}
              positions={[
                [radioLat!, radioLon!],
                [n.lat, n.lon],
              ]}
              pathOptions={{
                color: '#3b82f6',
                weight: 1.5,
                opacity: 0.5,
                dashArray: '6 4',
              }}
            />
          ))}
        {/* Radio node (bright blue) */}
        {hasRadio && (
          <CircleMarker
            center={[radioLat!, radioLon!]}
            radius={8}
            pathOptions={{
              color: '#1d4ed8',
              fillColor: '#3b82f6',
              fillOpacity: 1,
              weight: 2,
            }}
          >
            <Popup>
              <span className="text-sm font-medium">{radioName || 'Our Radio'}</span>
            </Popup>
          </CircleMarker>
        )}
        {/* Neighbor nodes (SNR-colored) */}
        {valid.map((n, i) => (
          <CircleMarker
            key={i}
            center={[n.lat, n.lon]}
            radius={6}
            pathOptions={{
              color: '#000',
              fillColor: QUALITY_COLORS[snrQuality(n.snr)],
              fillOpacity: 0.8,
              weight: 1,
            }}
          >
            <Popup>
              <NeighborPopup neighbor={n} onOpenNode={onOpenNode} onShowOnMap={onShowOnMap} />
            </Popup>
          </CircleMarker>
        ))}
      </MapContainer>
    </div>
  );
}

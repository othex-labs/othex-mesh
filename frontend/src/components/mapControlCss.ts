/** Shared Othex Leaflet control styling (44 px zoom, dark controls); other maps reuse it. */
export const MAP_CONTROL_CSS = `
.ox-map .leaflet-container { font-family: inherit; }
.ox-map .leaflet-bar { border: none; box-shadow: none; border-radius: var(--othex-radius, 10px); overflow: hidden; }
.ox-map .leaflet-bar a { width: 44px; height: 44px; line-height: 44px; font-size: 20px; font-weight: 400; background: hsl(var(--card)); color: hsl(var(--foreground)); border-bottom: none; }
.ox-map .leaflet-bar a:hover, .ox-map .leaflet-bar a:focus-visible { background: hsl(var(--accent)); color: hsl(var(--accent-foreground)); }
.ox-map .leaflet-bar a.leaflet-disabled { background: hsl(var(--card)); color: hsl(var(--muted-foreground) / 0.45); }
.ox-map .leaflet-control-layers { background: hsl(var(--card)); color: hsl(var(--foreground)); border: none; box-shadow: none; border-radius: var(--othex-radius, 10px); }
.ox-map .leaflet-control-layers-toggle { width: 44px; height: 44px; background-size: 22px 22px; }
.ox-map[data-map-tone='dark'] .leaflet-control-layers-toggle { filter: invert(0.7); }
.ox-map .leaflet-control-layers-expanded { padding: 4px 12px; }
.ox-map .leaflet-control-layers-base label { display: flex; align-items: center; min-height: 44px; margin: 0; }
.ox-map .leaflet-control-layers-base label > span, .ox-map .leaflet-control-layers-base label > div { display: flex; align-items: center; gap: 8px; }
.ox-map .leaflet-control-layers-selector { margin: 0; top: 0; accent-color: hsl(var(--primary)); }
.ox-map .leaflet-control-layers-separator { display: none; }
.ox-map .leaflet-control-attribution { background: hsl(var(--card) / 0.8); color: hsl(var(--muted-foreground)); }
.ox-map .leaflet-control-attribution a { color: hsl(var(--primary)); }
.ox-map .leaflet-popup-content-wrapper, .ox-map .leaflet-popup-tip { background: hsl(var(--popover)); color: hsl(var(--popover-foreground)); box-shadow: none; }
.ox-map .leaflet-container a.leaflet-popup-close-button { color: hsl(var(--muted-foreground)); }
.ox-map .othex-map-arrow { background: none; border: none; }
.ox-map .othex-dark-tiles { filter: invert(1) hue-rotate(180deg) brightness(0.8) contrast(0.85) saturate(0.5); }
`;

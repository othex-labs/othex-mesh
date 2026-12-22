import { ExternalLink } from 'lucide-react';

import { ANALYZER_URL, useAnalyzerLookupsOn } from '../networkApi';

interface Credit {
  name: string;
  url: string;
  source: string;
  license: string;
  about: string;
}

const CREDITS: Credit[] = [
  {
    name: 'MeshCore',
    url: 'https://github.com/meshcore-dev/MeshCore',
    source: 'meshcore-dev/MeshCore',
    license: 'MIT',
    about: 'The mesh radio firmware and the companion protocol.',
  },
  {
    name: 'MeshCore Open',
    url: 'https://github.com/zjs81/meshcore-open',
    source: 'zjs81/meshcore-open',
    license: 'MIT',
    about:
      'An open MeshCore client app: hop resolver, map link colors, contact sharing, repeater commands, GIFs and reactions.',
  },
  {
    name: 'meshcore-bot',
    url: 'https://github.com/agessaman/meshcore-bot',
    source: 'agessaman/meshcore-bot',
    license: 'MIT',
    about: 'A bot for MeshCore networks: command formats, rate limits and the mesh graph.',
  },
  {
    name: 'meshcore_py',
    url: 'https://github.com/fdlamotte/meshcore_py',
    source: 'fdlamotte/meshcore_py',
    license: 'MIT',
    about: 'The Python library for MeshCore companion radios.',
  },
  {
    name: 'MESHTop',
    url: 'https://github.com/HamRadioDude/MESHTop',
    source: 'HamRadioDude/MESHTop',
    license: 'MIT; emoji assets under the SIL Open Font License (OFL)',
    about: 'MeshCore network tools and emoji assets.',
  },
  {
    name: 'RemoteTerm for MeshCore',
    url: 'https://github.com/jkingsman/Remote-Terminal-for-MeshCore',
    source: 'jkingsman/Remote-Terminal-for-MeshCore',
    license: 'MIT',
    about: 'By Jack Kingsman. The web client and server for MeshCore companion radios.',
  },
];

/** Othex: open source credits and data sources. */
export default function CreditsPage() {
  // 1.2.0: the analyzer is credited either way; its link shows only while lookups are on
  const lookupsOn = useAnalyzerLookupsOn();
  return (
    <div className="flex-1 overflow-y-auto">
      <div className="mx-auto max-w-2xl px-4 py-6 md:px-6 md:py-8">
        <h1 className="text-lg font-medium text-foreground">Credits</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          Othex Mesh brings many open source projects together into one tool. Thank you to these
          projects and their authors.
        </p>

        <ul className="mt-6 space-y-6">
          {CREDITS.map((credit) => (
            <li key={credit.source}>
              <a
                href={credit.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex min-h-[44px] items-center text-base font-medium text-primary hover:underline"
              >
                {credit.name}
              </a>
              <p className="text-sm text-foreground">{credit.about}</p>
              <p className="mt-1 text-sm text-muted-foreground">
                {credit.source} · License: {credit.license}
              </p>
            </li>
          ))}
        </ul>

        <h2 className="mt-10 text-base font-medium text-foreground">Data sources</h2>
        <ul className="mt-2 space-y-6">
          <li>
            {lookupsOn ? (
              <a
                href={ANALYZER_URL}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex min-h-[44px] items-center gap-1 text-base font-medium text-primary hover:underline"
              >
                Florida mesh analyzer
                <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              </a>
            ) : (
              <p className="flex min-h-[44px] items-center text-base text-foreground">
                Florida mesh analyzer
              </p>
            )}
            <p className="text-sm text-foreground">
              Used read-only through its API ({ANALYZER_URL.replace(/^https?:\/\//, '')}), only
              while analyzer lookups are on.
            </p>
          </li>
          <li>
            <p className="text-base text-foreground">Maps, images and bot lookups</p>
            <p className="text-sm text-foreground">
              Leaflet with OpenStreetMap, OpenTopoMap and Esri tiles; meshpic.org for image links;
              and public APIs for the bot: DuckDuckGo, Google News, ESPN, Yahoo Finance, CoinGecko,
              gold-api.com, Wikipedia, NOAA Tides and Currents, NOAA SWPC, the National Hurricane
              Center, Open-Meteo, zippopotam.us, USGS, hamqsl.com, Launch Library 2, wheretheiss.at,
              adsb.lol, callook.info and dictionaryapi.dev.
            </p>
          </li>
        </ul>

        <p className="mt-10 text-sm text-muted-foreground">
          Full license texts are in each project&apos;s source repository. The Othex Mesh notice
          file is othex/NOTICE.md.
        </p>
      </div>
    </div>
  );
}

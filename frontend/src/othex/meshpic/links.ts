// Othex: meshpic.org links in message text. Only this one fixed host is ever
// turned into an image address; the id is checked against a strict pattern.

export const MESHPIC_ORIGIN = 'https://meshpic.org';

/** Paths on meshpic.org that are pages of the site, not image links. */
const RESERVED = new Set(['upload', 'static', 'image', 'api', 'about', 'terms', 'privacy', 'faq']);

const ID_RE = /^[A-Za-z0-9]{1,32}$/;
// Host must stand alone (no "evilmeshpic.org"), the id must end the link
// ("meshpic.org/abc/x" or "meshpic.org/abc.png" are not image links).
const LINK_RE =
  /(?<![A-Za-z0-9.@/=?&#%_~+:-])(?:https?:\/\/)?(?:www\.)?meshpic\.org\/([A-Za-z0-9]{1,32})(?![A-Za-z0-9_/-]|\.[A-Za-z0-9])/gi;

/** At most this many previews per message. */
export const MAX_PREVIEWS = 3;

export function isMeshpicId(id: string): boolean {
  return ID_RE.test(id) && !RESERVED.has(id.toLowerCase());
}

/** The meshpic ids in a message, in order, without repeats. */
export function findMeshpicIds(text: string, limit = MAX_PREVIEWS): string[] {
  const ids: string[] = [];
  if (!text || !/meshpic\.org/i.test(text)) return ids;
  for (const match of text.matchAll(LINK_RE)) {
    const id = match[1];
    if (!isMeshpicId(id) || ids.includes(id)) continue;
    ids.push(id);
    if (ids.length >= limit) break;
  }
  return ids;
}

/** Every meshpic.org image link in `text` (with or without https://), with where it sits. */
export function findMeshpicLinks(text: string): { start: number; text: string; id: string }[] {
  const found: { start: number; text: string; id: string }[] = [];
  if (!text || !/meshpic\.org/i.test(text)) return found;
  for (const match of text.matchAll(LINK_RE)) {
    if (!isMeshpicId(match[1]) || match.index === undefined) continue;
    found.push({ start: match.index, text: match[0], id: match[1] });
  }
  return found;
}

function checked(id: string): string {
  if (!isMeshpicId(id)) throw new Error('not a meshpic id');
  return id;
}

export function meshpicPageUrl(id: string): string {
  return `${MESHPIC_ORIGIN}/${checked(id)}`;
}

/** Small preview, as meshpic's own page shows it. */
export function meshpicThumbUrl(id: string): string {
  return `${MESHPIC_ORIGIN}/image/${checked(id)}?s=t`;
}

/** The (first) image at full size. */
export function meshpicImageUrl(id: string): string {
  return `${MESHPIC_ORIGIN}/image/${checked(id)}`;
}

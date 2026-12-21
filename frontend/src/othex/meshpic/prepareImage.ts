// Othex: get an image ready for meshpic, in the browser, before it leaves the device.
//
// Every still image is drawn onto a canvas and saved again (about 1600 px on
// the long side, WebP 0.8, JPEG where WebP is not available). That drops all
// EXIF data (GPS position, camera, time) by construction. The result is then
// scrubbed again at the byte level and checked: if any metadata block is left,
// nothing is uploaded.
//
// Animated GIFs cannot go through a canvas without losing the animation, so
// they are rebuilt from their frames, frame timing and loop setting only
// (comments, text and application blocks go), and only when 10 MB or less.

export const MAX_UPLOAD_BYTES = 10 * 1024 * 1024; // meshpic's own limit
export const MAX_INPUT_BYTES = 40 * 1024 * 1024; // larger files are not even opened
export const MAX_EDGE = 1600;
export const QUALITY = 0.8;
/** Larger pictures are not decoded (a phone could run out of memory). */
export const MAX_PIXELS = 100_000_000;

export type ImageType = 'image/jpeg' | 'image/png' | 'image/gif' | 'image/webp';

export type PrepareErrorKind = 'type' | 'too-big' | 'unreadable';

export class PrepareError extends Error {
  kind: PrepareErrorKind;
  constructor(kind: PrepareErrorKind, message: string) {
    super(message);
    this.name = 'PrepareError';
    this.kind = kind;
  }
}

export interface PreparedImage {
  blob: Blob;
  type: ImageType;
  width: number | null;
  height: number | null;
  animated: boolean;
  originalBytes: number;
}

export interface Encoded {
  blob: Blob;
  width: number;
  height: number;
}

/** Draw and save again. Swappable so tests can run without a real canvas. */
export type Reencoder = (
  file: Blob,
  opts: { maxEdge: number; quality: number }
) => Promise<Encoded>;

// ------------------------------------------------------------------ bytes

export function sniffImageType(b: Uint8Array): ImageType | null {
  if (b.length >= 3 && b[0] === 0xff && b[1] === 0xd8 && b[2] === 0xff) return 'image/jpeg';
  if (
    b.length >= 8 &&
    b[0] === 0x89 &&
    b[1] === 0x50 &&
    b[2] === 0x4e &&
    b[3] === 0x47 &&
    b[4] === 0x0d &&
    b[5] === 0x0a &&
    b[6] === 0x1a &&
    b[7] === 0x0a
  )
    return 'image/png';
  if (b.length >= 6 && ascii(b, 0, 6).match(/^GIF8[79]a$/)) return 'image/gif';
  if (b.length >= 12 && ascii(b, 0, 4) === 'RIFF' && ascii(b, 8, 12) === 'WEBP')
    return 'image/webp';
  return null;
}

function ascii(b: Uint8Array, start: number, end: number): string {
  let s = '';
  for (let i = start; i < end && i < b.length; i++) s += String.fromCharCode(b[i]);
  return s;
}

function concat(parts: Uint8Array[]): Uint8Array {
  const total = parts.reduce((n, p) => n + p.length, 0);
  const out = new Uint8Array(total);
  let at = 0;
  for (const p of parts) {
    out.set(p, at);
    at += p.length;
  }
  return out;
}

function bad(): never {
  throw new PrepareError('unreadable', 'This image could not be read.');
}

// JPEG: keep only the segments needed to show the picture. APP1..APP15
// (EXIF, XMP, ICC, maker notes) and comments go; APP0 stays only as a plain
// JFIF header without a thumbnail.
function jpegSegments(b: Uint8Array, visit: (marker: number, start: number, end: number) => void) {
  let i = 2;
  while (i < b.length) {
    if (b[i] !== 0xff) bad();
    while (i < b.length && b[i] === 0xff) i++;
    const marker = b[i++];
    if (marker === undefined) bad();
    if (marker === 0xd9) {
      visit(marker, i - 2, i);
      return;
    }
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) {
      visit(marker, i - 2, i);
      continue;
    }
    if (i + 2 > b.length) bad();
    const len = (b[i] << 8) | b[i + 1];
    if (len < 2 || i + len > b.length) bad();
    if (marker === 0xda) {
      // Start of scan: the rest is picture data up to the end marker.
      visit(marker, i - 2, b.length);
      return;
    }
    visit(marker, i - 2, i + len);
    i += len;
  }
  bad(); // ended before the picture data
}

function jpegSegmentIsMetadata(b: Uint8Array, marker: number, start: number, end: number): boolean {
  if (marker === 0xfe || (marker >= 0xe1 && marker <= 0xef)) return true;
  if (marker === 0xe0) {
    const data = b.subarray(start + 4, end);
    if (ascii(data, 0, 5) !== 'JFIF\0') return true;
    // JFIF with an embedded thumbnail
    return data.length >= 14 && (data[12] !== 0 || data[13] !== 0);
  }
  return false;
}

export function scrubJpeg(b: Uint8Array): Uint8Array {
  const parts: Uint8Array[] = [b.subarray(0, 2)];
  jpegSegments(b, (marker, start, end) => {
    if (!jpegSegmentIsMetadata(b, marker, start, end)) parts.push(b.subarray(start, end));
  });
  return concat(parts);
}

// PNG: keep a known list of picture chunks; text, eXIf, tIME, iCCP and
// anything unknown go.
const PNG_KEEP = new Set([
  'IHDR',
  'PLTE',
  'IDAT',
  'IEND',
  'tRNS',
  'gAMA',
  'cHRM',
  'sRGB',
  'pHYs',
  'sBIT',
  'bKGD',
  'acTL',
  'fcTL',
  'fdAT',
]);

function pngChunks(b: Uint8Array, visit: (type: string, start: number, end: number) => void) {
  let i = 8;
  while (i < b.length) {
    if (i + 12 > b.length) bad();
    const len = ((b[i] << 24) >>> 0) + (b[i + 1] << 16) + (b[i + 2] << 8) + b[i + 3];
    const end = i + 12 + len;
    if (end > b.length) bad();
    const type = ascii(b, i + 4, i + 8);
    visit(type, i, end);
    i = end;
    if (type === 'IEND') return;
  }
  bad(); // no end chunk
}

export function scrubPng(b: Uint8Array): Uint8Array {
  const parts: Uint8Array[] = [b.subarray(0, 8)];
  pngChunks(b, (type, start, end) => {
    if (PNG_KEEP.has(type)) parts.push(b.subarray(start, end));
  });
  return concat(parts);
}

// WebP: keep the picture chunks; EXIF, XMP and ICCP go, and the extended
// header's flags for them are cleared.
const WEBP_KEEP = new Set(['VP8 ', 'VP8L', 'VP8X', 'ALPH', 'ANIM', 'ANMF']);

function webpChunks(b: Uint8Array, visit: (type: string, start: number, end: number) => void) {
  let i = 12;
  while (i < b.length) {
    if (i + 8 > b.length) bad();
    const len = (b[i + 4] | (b[i + 5] << 8) | (b[i + 6] << 16) | (b[i + 7] << 24)) >>> 0;
    const end = i + 8 + len + (len & 1);
    if (i + 8 + len > b.length) bad();
    visit(ascii(b, i, i + 4), i, Math.min(end, b.length));
    i = end;
  }
}

export function scrubWebp(b: Uint8Array): Uint8Array {
  const parts: Uint8Array[] = [];
  webpChunks(b, (type, start, end) => {
    if (!WEBP_KEEP.has(type)) return;
    const chunk = b.slice(start, end);
    if (type === 'VP8X' && chunk.length > 8) chunk[8] &= ~(0x20 | 0x08 | 0x04);
    parts.push(chunk);
  });
  const body = concat(parts);
  const out = new Uint8Array(12 + body.length);
  out.set(b.subarray(0, 12));
  out.set(body, 12);
  const size = out.length - 8;
  out[4] = size & 0xff;
  out[5] = (size >> 8) & 0xff;
  out[6] = (size >> 16) & 0xff;
  out[7] = (size >>> 24) & 0xff;
  return out;
}

// GIF: walk the blocks. Only frames, frame control blocks and the loop count
// are kept; the loop block is written fresh, so nothing else rides along.
interface GifBlock {
  kind: 'header' | 'image' | 'ext' | 'trailer';
  label?: number;
  start: number;
  end: number;
}

function skipSubBlocks(b: Uint8Array, i: number): number {
  for (;;) {
    if (i >= b.length) bad();
    const size = b[i];
    i += 1 + size;
    if (size === 0) return i;
  }
}

function gifBlocks(b: Uint8Array): GifBlock[] {
  if (b.length < 13) bad();
  const blocks: GifBlock[] = [];
  let i = 13;
  if (b[10] & 0x80) i += 3 * (1 << ((b[10] & 0x07) + 1));
  if (i > b.length) bad();
  blocks.push({ kind: 'header', start: 0, end: i });
  while (i < b.length) {
    const start = i;
    const tag = b[i];
    if (tag === 0x3b) {
      blocks.push({ kind: 'trailer', start, end: i + 1 });
      return blocks;
    }
    if (tag === 0x21) {
      const label = b[i + 1];
      i = skipSubBlocks(b, i + 2);
      blocks.push({ kind: 'ext', label, start, end: i });
    } else if (tag === 0x2c) {
      if (i + 10 > b.length) bad();
      const packed = b[i + 9];
      i += 10;
      if (packed & 0x80) i += 3 * (1 << ((packed & 0x07) + 1));
      i = skipSubBlocks(b, i + 1); // LZW minimum code size, then data
      blocks.push({ kind: 'image', start, end: i });
    } else {
      bad();
    }
  }
  bad();
}

// A graphics control block (frame delay, transparency): exactly 4 bytes.
function gifIsControl(b: Uint8Array, block: GifBlock): boolean {
  return (
    block.label === 0xf9 &&
    block.end - block.start === 8 &&
    b[block.start + 2] === 4 &&
    b[block.start + 7] === 0
  );
}

// The loop setting: an application block NETSCAPE2.0 / ANIMEXTS1.0 holding
// only the loop count. Returns the count, or null for anything else.
function gifLoopCount(b: Uint8Array, block: GifBlock): number | null {
  if (block.label !== 0xff || block.end - block.start !== 19 || b[block.start + 2] !== 11) {
    return null;
  }
  const app = ascii(b, block.start + 3, block.start + 14);
  if (app !== 'NETSCAPE2.0' && app !== 'ANIMEXTS1.0') return null;
  const at = block.start + 14;
  if (b[at] !== 3 || b[at + 1] !== 1 || b[at + 4] !== 0) return null;
  return b[at + 2] | (b[at + 3] << 8);
}

// Only frame control blocks and a plain loop setting are allowed; comments,
// plain-text blocks, other application blocks and unknown blocks are not.
function gifExtIsMetadata(b: Uint8Array, block: GifBlock): boolean {
  if (gifIsControl(b, block)) return false;
  if (gifLoopCount(b, block) !== null) {
    return ascii(b, block.start + 3, block.start + 14) !== 'NETSCAPE2.0';
  }
  return true;
}

function gifLoopBlock(count: number): Uint8Array {
  const id = 'NETSCAPE2.0';
  const out = new Uint8Array(19);
  out.set([0x21, 0xff, 11]);
  for (let i = 0; i < 11; i++) out[3 + i] = id.charCodeAt(i);
  out.set([3, 1, count & 0xff, (count >> 8) & 0xff, 0], 14);
  return out;
}

export function gifFrameCount(b: Uint8Array): number {
  return gifBlocks(b).filter((x) => x.kind === 'image').length;
}

/** Rebuilt from its parts: frames, frame control blocks and a clean loop setting. */
export function scrubGif(b: Uint8Array): Uint8Array {
  const parts: Uint8Array[] = [];
  let looped = false;
  for (const block of gifBlocks(b)) {
    if (block.kind !== 'ext') {
      parts.push(b.subarray(block.start, block.end));
    } else if (gifIsControl(b, block)) {
      parts.push(b.subarray(block.start, block.end));
    } else {
      const count = gifLoopCount(b, block);
      if (count !== null && !looped) {
        parts.push(gifLoopBlock(count));
        looped = true;
      }
    }
  }
  return concat(parts);
}

/** True when any known metadata block (EXIF, GPS, XMP, comments, text) is present. */
export function hasMetadata(b: Uint8Array): boolean {
  const type = sniffImageType(b);
  let found = false;
  if (type === 'image/jpeg') {
    jpegSegments(b, (marker, start, end) => {
      if (jpegSegmentIsMetadata(b, marker, start, end)) found = true;
    });
  } else if (type === 'image/png') {
    pngChunks(b, (t) => {
      if (!PNG_KEEP.has(t)) found = true;
    });
  } else if (type === 'image/webp') {
    webpChunks(b, (t, start) => {
      if (!WEBP_KEEP.has(t)) found = true;
      if (t === 'VP8X' && b[start + 8] & (0x20 | 0x08 | 0x04)) found = true;
    });
  } else if (type === 'image/gif') {
    const exts = gifBlocks(b).filter((x) => x.kind === 'ext');
    const loops = exts.filter((x) => gifLoopCount(b, x) !== null).length;
    found = loops > 1 || exts.some((x) => gifExtIsMetadata(b, x));
  } else {
    return true; // unknown bytes are never sent
  }
  return found;
}

export function scrubMetadata(b: Uint8Array): Uint8Array {
  switch (sniffImageType(b)) {
    case 'image/jpeg':
      return scrubJpeg(b);
    case 'image/png':
      return scrubPng(b);
    case 'image/webp':
      return scrubWebp(b);
    case 'image/gif':
      return scrubGif(b);
    default:
      return bad();
  }
}

// ------------------------------------------------------------------ size

const be16 = (b: Uint8Array, i: number) => (b[i] << 8) | b[i + 1];
const le16 = (b: Uint8Array, i: number) => b[i] | (b[i + 1] << 8);
const le24 = (b: Uint8Array, i: number) => b[i] | (b[i + 1] << 8) | (b[i + 2] << 16);

/** Width and height from the file header, before decoding; null if not found. */
export function imageDimensions(b: Uint8Array): { width: number; height: number } | null {
  try {
    switch (sniffImageType(b)) {
      case 'image/png':
        if (b.length < 24 || ascii(b, 12, 16) !== 'IHDR') return null;
        return {
          width: ((b[16] << 24) >>> 0) + (b[17] << 16) + be16(b, 18),
          height: ((b[20] << 24) >>> 0) + (b[21] << 16) + be16(b, 22),
        };
      case 'image/gif':
        return b.length >= 10 ? { width: le16(b, 6), height: le16(b, 8) } : null;
      case 'image/jpeg': {
        let found: { width: number; height: number } | null = null;
        jpegSegments(b, (marker, start) => {
          const sof = marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker);
          if (sof && !found) found = { width: be16(b, start + 7), height: be16(b, start + 5) };
        });
        return found;
      }
      case 'image/webp': {
        let found: { width: number; height: number } | null = null;
        webpChunks(b, (type, start) => {
          if (found) return;
          const d = start + 8;
          if (type === 'VP8X') found = { width: le24(b, d + 4) + 1, height: le24(b, d + 7) + 1 };
          else if (type === 'VP8L' && b[d] === 0x2f) {
            const bits = (b[d + 1] | (b[d + 2] << 8) | (b[d + 3] << 16) | (b[d + 4] << 24)) >>> 0;
            found = { width: (bits & 0x3fff) + 1, height: ((bits >>> 14) & 0x3fff) + 1 };
          } else if (type === 'VP8 ') {
            found = { width: le16(b, d + 6) & 0x3fff, height: le16(b, d + 8) & 0x3fff };
          }
        });
        return found;
      }
      default:
        return null;
    }
  } catch {
    return null;
  }
}

// ------------------------------------------------------------------ canvas

function canvasToBlob(canvas: HTMLCanvasElement, type: string, quality: number) {
  return new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, type, quality));
}

async function decode(
  file: Blob
): Promise<{ source: CanvasImageSource; w: number; h: number; done: () => void }> {
  if (typeof createImageBitmap === 'function') {
    // Turned upright from the EXIF orientation before that data is dropped.
    const bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
    return { source: bitmap, w: bitmap.width, h: bitmap.height, done: () => bitmap.close() };
  }
  const url = URL.createObjectURL(file);
  try {
    const img = new Image();
    img.decoding = 'async';
    img.src = url;
    await img.decode();
    return { source: img, w: img.naturalWidth, h: img.naturalHeight, done: () => undefined };
  } finally {
    URL.revokeObjectURL(url);
  }
}

export const canvasReencode: Reencoder = async (file, { maxEdge, quality }) => {
  const img = await decode(file);
  try {
    if (!img.w || !img.h) bad();
    const scale = Math.min(1, maxEdge / Math.max(img.w, img.h));
    const width = Math.max(1, Math.round(img.w * scale));
    const height = Math.max(1, Math.round(img.h * scale));
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    if (!ctx) bad();
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(img.source, 0, 0, width, height);
    let blob = await canvasToBlob(canvas, 'image/webp', quality);
    if (!blob || blob.type !== 'image/webp') {
      // No WebP here: JPEG, on white where the picture is see-through.
      ctx.globalCompositeOperation = 'destination-over';
      ctx.fillStyle = '#ffffff';
      ctx.fillRect(0, 0, width, height);
      blob = await canvasToBlob(canvas, 'image/jpeg', quality);
    }
    if (!blob) bad();
    return { blob, width, height };
  } finally {
    img.done();
  }
};

// ------------------------------------------------------------------ main

const STEPS = [
  { maxEdge: MAX_EDGE, quality: QUALITY },
  { maxEdge: 1280, quality: 0.7 },
  { maxEdge: 1024, quality: 0.6 },
];

export async function bytesOf(blob: Blob): Promise<Uint8Array> {
  if (typeof blob.arrayBuffer === 'function') return new Uint8Array(await blob.arrayBuffer());
  // Older engines (and the test DOM) only have FileReader.
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer));
    reader.onerror = () => reject(reader.error ?? new Error('read failed'));
    reader.readAsArrayBuffer(blob);
  });
}

function finish(bytes: Uint8Array): { blob: Blob; type: ImageType } {
  const type = sniffImageType(bytes);
  if (!type) bad();
  const clean = scrubMetadata(bytes);
  if (hasMetadata(clean)) {
    throw new PrepareError('unreadable', 'Image details could not be removed, so it was not sent.');
  }
  return { blob: new Blob([clean as BlobPart], { type }), type };
}

/** Clean, shrink and check an image picked, pasted or dropped by the user. */
export async function prepareImage(
  file: Blob,
  reencode: Reencoder = canvasReencode
): Promise<PreparedImage> {
  if (file.size === 0) throw new PrepareError('unreadable', 'The image is empty.');
  if (file.size > MAX_INPUT_BYTES) {
    throw new PrepareError('too-big', 'This image is too large to open (over 40 MB).');
  }
  const original = await bytesOf(file);
  const sniffed = sniffImageType(original);
  if (!sniffed && !(file.type || '').startsWith('image/')) {
    throw new PrepareError('type', 'Only JPG, PNG, GIF and WebP images can be sent.');
  }
  const dims = imageDimensions(original);
  if (dims && dims.width * dims.height > MAX_PIXELS) {
    throw new PrepareError(
      'too-big',
      'This picture is too large to prepare here (over 100 megapixels). Try a smaller copy.'
    );
  }

  if (sniffed === 'image/gif') {
    let frames = 0;
    try {
      frames = gifFrameCount(original);
    } catch {
      frames = 0;
    }
    if (frames > 1) {
      if (original.length > MAX_UPLOAD_BYTES) {
        throw new PrepareError(
          'too-big',
          'This animated GIF is over 10 MB. Animated GIFs are sent as they are, so it cannot be made smaller here.'
        );
      }
      const done = finish(original);
      return { ...done, width: null, height: null, animated: true, originalBytes: file.size };
    }
  }

  for (const step of STEPS) {
    let encoded: Encoded;
    try {
      encoded = await reencode(file, step);
    } catch (err) {
      if (err instanceof PrepareError) throw err;
      if (!sniffed)
        throw new PrepareError('type', 'Only JPG, PNG, GIF and WebP images can be sent.');
      throw new PrepareError('unreadable', 'This image could not be read.');
    }
    const done = finish(await bytesOf(encoded.blob));
    if (done.blob.size <= MAX_UPLOAD_BYTES) {
      return {
        ...done,
        width: encoded.width,
        height: encoded.height,
        animated: false,
        originalBytes: file.size,
      };
    }
  }
  throw new PrepareError('too-big', 'This image is still over 10 MB after shrinking it.');
}

/** The first image file in a paste or drop, if any. */
export function firstImageFile(list: DataTransfer | null | undefined): File | null {
  if (!list) return null;
  for (const item of Array.from(list.items ?? [])) {
    if (item.kind === 'file' && item.type.startsWith('image/')) {
      const file = item.getAsFile();
      if (file) return file;
    }
  }
  for (const file of Array.from(list.files ?? [])) {
    if (file.type.startsWith('image/')) return file;
  }
  return null;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} bytes`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

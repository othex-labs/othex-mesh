import { afterEach, describe, expect, it, vi } from 'vitest';

import { findMeshpicIds, meshpicImageUrl, meshpicPageUrl, meshpicThumbUrl } from '../meshpic/links';
import {
  bytesOf,
  canvasReencode,
  gifFrameCount,
  hasMetadata,
  imageDimensions,
  MAX_UPLOAD_BYTES,
  prepareImage,
  PrepareError,
  scrubMetadata,
  sniffImageType,
  type Reencoder,
} from '../meshpic/prepareImage';
import { expiresIn, MeshpicApiError, uploadImage } from '../meshpic/api';

const enc = new TextEncoder();
const u8 = (...parts: (number[] | Uint8Array | string)[]) => {
  const arrays = parts.map((p) =>
    typeof p === 'string' ? enc.encode(p) : p instanceof Uint8Array ? p : Uint8Array.from(p)
  );
  const out = new Uint8Array(arrays.reduce((n, a) => n + a.length, 0));
  let at = 0;
  for (const a of arrays) {
    out.set(a, at);
    at += a.length;
  }
  return out;
};
const be16 = (n: number) => [(n >> 8) & 0xff, n & 0xff];
const be32 = (n: number) => [(n >>> 24) & 0xff, (n >> 16) & 0xff, (n >> 8) & 0xff, n & 0xff];
const le32 = (n: number) => [n & 0xff, (n >> 8) & 0xff, (n >> 16) & 0xff, (n >>> 24) & 0xff];
const has = (hay: Uint8Array, needle: string) => {
  const n = enc.encode(needle);
  outer: for (let i = 0; i + n.length <= hay.length; i++) {
    for (let j = 0; j < n.length; j++) if (hay[i + j] !== n[j]) continue outer;
    return true;
  }
  return false;
};

const GPS = 'GPS 38.6224N 97.5373W';
function seg(marker: number, payload: Uint8Array | string) {
  const body = typeof payload === 'string' ? enc.encode(payload) : payload;
  return u8([0xff, marker], be16(body.length + 2), body);
}
const JFIF = seg(0xe0, u8('JFIF\0', [1, 1, 0, 0, 1, 0, 1, 0, 0]));
const EXIF = seg(0xe1, u8('Exif\0\0MM\0*', GPS, ' Pixel 9 Pro'));
const XMP = seg(0xe1, 'http://ns.adobe.com/xap/1.0/\0<x:xmpmeta>photoshop:City Springfield');
const ICC = seg(0xe2, 'ICC_PROFILE\0device: Pixel');
const COMMENT = seg(0xfe, 'Taken at home');
const DQT = seg(0xdb, u8([0], new Uint8Array(64)));
const SOS = u8(seg(0xda, u8([1, 1, 0, 0, 63, 0])), [0x12, 0x34, 0xff, 0x00, 0x56, 0xff, 0xd9]);
const jpeg = (...segments: Uint8Array[]) => u8([0xff, 0xd8], ...segments, SOS);
const DIRTY_JPEG = jpeg(JFIF, EXIF, XMP, ICC, COMMENT, DQT);
const CLEAN_JPEG = jpeg(JFIF, DQT);

function pngChunk(type: string, data: Uint8Array | string) {
  const body = typeof data === 'string' ? enc.encode(data) : data;
  return u8(be32(body.length), type, body, [0, 0, 0, 0]);
}
const PNG_SIG = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const DIRTY_PNG = u8(
  PNG_SIG,
  pngChunk('IHDR', new Uint8Array(13)),
  pngChunk('tEXt', 'Comment\0' + GPS),
  pngChunk('eXIf', 'MM\0*' + GPS),
  pngChunk('iTXt', 'XML:com.adobe.xmp\0\0\0\0\0<x/>'),
  pngChunk('tIME', new Uint8Array(7)),
  pngChunk('IDAT', new Uint8Array(10)),
  pngChunk('IEND', new Uint8Array(0))
);

function riffChunk(type: string, data: Uint8Array | string) {
  const body = typeof data === 'string' ? enc.encode(data) : data;
  return u8(type, le32(body.length), body, body.length & 1 ? [0] : []);
}
function webp(...chunks: Uint8Array[]) {
  const body = u8('WEBP', ...chunks);
  return u8('RIFF', le32(body.length), body);
}
const VP8X = riffChunk('VP8X', u8([0x08 | 0x04 | 0x20 | 0x10, 0, 0, 0], new Uint8Array(6)));
const DIRTY_WEBP = webp(
  VP8X,
  riffChunk('ICCP', 'profile'),
  riffChunk('VP8 ', new Uint8Array(20)),
  riffChunk('EXIF', 'MM\0*' + GPS),
  riffChunk('XMP ', '<x:xmpmeta/>')
);
const CLEAN_WEBP = webp(riffChunk('VP8 ', new Uint8Array(20)));

const gifImage = u8([0x2c, 0, 0, 0, 0, 1, 0, 1, 0, 0], [2, 2, 0x4c, 0x01, 0]);
const gifExt = (label: number, data: Uint8Array | string) => {
  const body = typeof data === 'string' ? enc.encode(data) : data;
  return u8([0x21, label, body.length], body, [0]);
};
const NETSCAPE = u8([0x21, 0xff, 11], 'NETSCAPE2.0', [3, 1, 0, 0, 0]);
const animatedGif = (...extra: Uint8Array[]) =>
  u8(
    'GIF89a',
    [1, 0, 1, 0, 0x80, 0, 0],
    [0, 0, 0, 255, 255, 255], // global colour table, 2 entries
    NETSCAPE,
    ...extra,
    gifExt(0xf9, u8([0, 10, 0, 0])),
    gifImage,
    gifExt(0xf9, u8([0, 10, 0, 0])),
    gifImage,
    [0x3b]
  );
const DIRTY_GIF = animatedGif(
  gifExt(0xfe, GPS),
  u8([0x21, 0xff, 11], 'XMP DataXMP', [5], '<x/>!', [0])
);

const blob = (b: Uint8Array, type = '') => new Blob([b as BlobPart], { type });

// ------------------------------------------------------------------ metadata

describe('metadata removal', () => {
  it('finds EXIF/GPS, XMP, ICC and comments in a JPEG and removes all of them', () => {
    expect(sniffImageType(DIRTY_JPEG)).toBe('image/jpeg');
    expect(hasMetadata(DIRTY_JPEG)).toBe(true);
    const clean = scrubMetadata(DIRTY_JPEG);
    expect(hasMetadata(clean)).toBe(false);
    expect(has(clean, 'GPS')).toBe(false);
    expect(has(clean, 'Exif')).toBe(false);
    expect(has(clean, 'Pixel')).toBe(false);
    expect(has(clean, 'Springfield')).toBe(false);
    expect(has(clean, 'Taken at home')).toBe(false);
    expect(Array.from(clean)).toEqual(Array.from(CLEAN_JPEG));
  });

  it('drops a JFIF header that carries a thumbnail', () => {
    const thumbJfif = seg(0xe0, u8('JFIF\0', [1, 1, 0, 0, 1, 0, 1, 2, 2], new Uint8Array(12)));
    const img = jpeg(thumbJfif, DQT);
    expect(hasMetadata(img)).toBe(true);
    expect(hasMetadata(scrubMetadata(img))).toBe(false);
  });

  it('cleans PNG text, eXIf and time chunks', () => {
    expect(hasMetadata(DIRTY_PNG)).toBe(true);
    const clean = scrubMetadata(DIRTY_PNG);
    expect(hasMetadata(clean)).toBe(false);
    expect(has(clean, 'GPS')).toBe(false);
    expect(has(clean, 'IHDR') && has(clean, 'IDAT') && has(clean, 'IEND')).toBe(true);
  });

  it('cleans WebP EXIF, XMP and ICC and clears their header flags', () => {
    expect(hasMetadata(DIRTY_WEBP)).toBe(true);
    const clean = scrubMetadata(DIRTY_WEBP);
    expect(hasMetadata(clean)).toBe(false);
    expect(has(clean, 'GPS')).toBe(false);
    expect(has(clean, 'XMP ')).toBe(false);
    const size = clean[4] | (clean[5] << 8) | (clean[6] << 16) | (clean[7] << 24);
    expect(size).toBe(clean.length - 8);
    expect(clean[20] & 0x2c).toBe(0); // VP8X flags (ICC, EXIF, XMP) off
    expect(clean[20] & 0x10).toBe(0x10); // alpha flag kept
    expect(hasMetadata(CLEAN_WEBP)).toBe(false);
  });

  it('keeps an animated GIF animated but drops its comments and foreign app blocks', () => {
    expect(gifFrameCount(DIRTY_GIF)).toBe(2);
    expect(hasMetadata(DIRTY_GIF)).toBe(true);
    const clean = scrubMetadata(DIRTY_GIF);
    expect(hasMetadata(clean)).toBe(false);
    expect(has(clean, 'GPS')).toBe(false);
    expect(has(clean, 'XMP')).toBe(false);
    expect(has(clean, 'NETSCAPE2.0')).toBe(true);
    expect(gifFrameCount(clean)).toBe(2);
  });

  it('rebuilds a GIF from frames, timing and the loop count only', () => {
    const sneaky = animatedGif(
      gifExt(0x01, u8(new Array(12).fill(0), [4], 'HOME')), // plain text block
      gifExt(0x99, 'odd'), // unknown block
      u8([0x21, 0xff, 11], 'NETSCAPE2.0', [3, 1, 5, 0], [4], 'HOME', [0]) // loop + extra data
    );
    expect(hasMetadata(sneaky)).toBe(true);
    const clean = scrubMetadata(sneaky);
    expect(hasMetadata(clean)).toBe(false);
    expect(has(clean, 'HOME')).toBe(false);
    expect(has(clean, 'odd')).toBe(false);
    expect(gifFrameCount(clean)).toBe(2);
    // one loop block, written fresh with the first loop count (0 = forever)
    const loops = [...new TextDecoder('latin1').decode(clean).matchAll(/NETSCAPE2\.0/g)];
    expect(loops).toHaveLength(1);
    expect(has(clean, 'NETSCAPE2.0\x03\x01\x00\x00\x00')).toBe(true);
  });

  it('reads the size from the header without decoding', () => {
    const png57 = u8(
      PNG_SIG,
      pngChunk('IHDR', u8(be32(5), be32(7), [8, 2, 0, 0, 0])),
      pngChunk('IEND', new Uint8Array(0))
    );
    expect(imageDimensions(png57)).toEqual({ width: 5, height: 7 });
    expect(imageDimensions(animatedGif())).toEqual({ width: 1, height: 1 });
    const sof = seg(0xc0, u8([8], be16(3000), be16(4000), [3]));
    expect(imageDimensions(jpeg(sof))).toEqual({ width: 4000, height: 3000 });
    const vp8x = riffChunk('VP8X', u8([0, 0, 0, 0], [0x7f, 0x3e, 0], [0xdf, 0x2e, 0]));
    expect(imageDimensions(webp(vp8x))).toEqual({ width: 16000, height: 12000 });
    expect(imageDimensions(enc.encode('<svg/>'))).toBeNull();
  });

  it('treats unknown bytes as never sendable', () => {
    expect(sniffImageType(enc.encode('<svg/>'))).toBeNull();
    expect(hasMetadata(enc.encode('<svg/>'))).toBe(true);
  });

  it('refuses broken files instead of guessing', () => {
    expect(() => scrubMetadata(DIRTY_JPEG.subarray(0, 20))).toThrow(PrepareError);
    expect(() => scrubMetadata(DIRTY_PNG.subarray(0, 30))).toThrow(PrepareError);
  });
});

// ------------------------------------------------------------------ prepareImage

describe('prepareImage', () => {
  it('re-encodes a still photo at 1600 px / 0.8 and sends no EXIF even if the encoder kept some', async () => {
    const reencode = vi.fn<Reencoder>(async () => ({
      blob: blob(DIRTY_JPEG, 'image/jpeg'), // a browser that copied metadata
      width: 1600,
      height: 1200,
    }));
    const out = await prepareImage(blob(DIRTY_JPEG, 'image/jpeg'), reencode);
    expect(reencode).toHaveBeenCalledWith(expect.any(Blob), { maxEdge: 1600, quality: 0.8 });
    expect(out.type).toBe('image/jpeg');
    expect(out.animated).toBe(false);
    expect([out.width, out.height]).toEqual([1600, 1200]);
    const sent = await bytesOf(out.blob);
    expect(hasMetadata(sent)).toBe(false);
    expect(has(sent, 'GPS')).toBe(false);
    expect(has(sent, 'Exif')).toBe(false);
  });

  it('steps down when the first result is still over 10 MB', async () => {
    const big = webp(riffChunk('VP8 ', new Uint8Array(MAX_UPLOAD_BYTES)));
    const results = [big, CLEAN_WEBP];
    const reencode = vi.fn<Reencoder>(async () => ({
      blob: blob(results.shift()!, 'image/webp'),
      width: 1280,
      height: 960,
    }));
    const out = await prepareImage(blob(DIRTY_PNG, 'image/png'), reencode);
    expect(reencode).toHaveBeenCalledTimes(2);
    expect(reencode.mock.calls[1][1]).toEqual({ maxEdge: 1280, quality: 0.7 });
    expect(out.blob.size).toBeLessThanOrEqual(MAX_UPLOAD_BYTES);
  });

  it('gives up with too-big when nothing gets under 10 MB', async () => {
    const big = webp(riffChunk('VP8 ', new Uint8Array(MAX_UPLOAD_BYTES)));
    const reencode: Reencoder = async () => ({ blob: blob(big), width: 1, height: 1 });
    await expect(prepareImage(blob(DIRTY_PNG, 'image/png'), reencode)).rejects.toMatchObject({
      kind: 'too-big',
    });
  });

  it('sends an animated GIF as it is (cleaned) when it is 10 MB or less', async () => {
    const reencode = vi.fn<Reencoder>();
    const out = await prepareImage(blob(DIRTY_GIF, 'image/gif'), reencode);
    expect(reencode).not.toHaveBeenCalled();
    expect(out.animated).toBe(true);
    const sent = await bytesOf(out.blob);
    expect(gifFrameCount(sent)).toBe(2);
    expect(hasMetadata(sent)).toBe(false);
  });

  it('warns about an animated GIF over 10 MB', async () => {
    const huge = u8(
      animatedGif(),
      new Uint8Array(0) // padding below
    );
    const padded = new Uint8Array(MAX_UPLOAD_BYTES + 10);
    padded.set(huge);
    // keep it a valid GIF: frames come first, extra bytes after the trailer are ignored
    await expect(prepareImage(blob(padded, 'image/gif'), vi.fn<Reencoder>())).rejects.toMatchObject(
      {
        kind: 'too-big',
        message: expect.stringContaining('animated GIF'),
      }
    );
  });

  it('refuses a picture too large to decode safely, before decoding', async () => {
    const sof = seg(0xc0, u8([8], be16(12000), be16(12000), [3]));
    const reencode = vi.fn<Reencoder>();
    await expect(prepareImage(blob(jpeg(sof), 'image/jpeg'), reencode)).rejects.toMatchObject({
      kind: 'too-big',
      message: expect.stringContaining('100 megapixels'),
    });
    expect(reencode).not.toHaveBeenCalled();
  });

  it('refuses files that are not images', async () => {
    await expect(
      prepareImage(blob(enc.encode('%PDF-1.7'), 'application/pdf'), vi.fn<Reencoder>())
    ).rejects.toMatchObject({ kind: 'type' });
    await expect(prepareImage(blob(new Uint8Array(0), 'image/png'))).rejects.toMatchObject({
      kind: 'unreadable',
    });
  });

  it('says type when the browser cannot read an unknown image kind', async () => {
    const reencode: Reencoder = async () => {
      throw new Error('decode failed');
    };
    await expect(
      prepareImage(blob(enc.encode('....ftypheic'), 'image/heic'), reencode)
    ).rejects.toMatchObject({ kind: 'type' });
  });
});

// ------------------------------------------------------------------ canvas resize

describe('canvasReencode', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function stubCanvas(webpWorks: boolean) {
    const draw = vi.fn();
    const ctx = {
      drawImage: draw,
      fillRect: vi.fn(),
      imageSmoothingEnabled: false,
      imageSmoothingQuality: 'low',
      globalCompositeOperation: 'source-over',
      fillStyle: '',
    };
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(
      (() => ctx) as unknown as HTMLCanvasElement['getContext']
    );
    const toBlob = vi
      .spyOn(HTMLCanvasElement.prototype, 'toBlob')
      .mockImplementation(function (cb, type) {
        if (type === 'image/webp' && webpWorks) cb(blob(CLEAN_WEBP, 'image/webp'));
        else cb(blob(CLEAN_JPEG, 'image/jpeg'));
      });
    return { draw, ctx, toBlob };
  }

  it('shrinks the long edge to 1600 and keeps the shape, turned upright', async () => {
    const close = vi.fn();
    const bitmap = { width: 4000, height: 3000, close };
    const cib = vi.fn(async () => bitmap);
    vi.stubGlobal('createImageBitmap', cib);
    const { draw, toBlob } = stubCanvas(true);
    const out = await canvasReencode(blob(DIRTY_JPEG, 'image/jpeg'), {
      maxEdge: 1600,
      quality: 0.8,
    });
    expect(cib).toHaveBeenCalledWith(expect.any(Blob), { imageOrientation: 'from-image' });
    expect([out.width, out.height]).toEqual([1600, 1200]);
    expect(draw).toHaveBeenCalledWith(bitmap, 0, 0, 1600, 1200);
    expect(toBlob).toHaveBeenCalledWith(expect.any(Function), 'image/webp', 0.8);
    expect(out.blob.type).toBe('image/webp');
    expect(close).toHaveBeenCalled();
  });

  it('never enlarges a small image and falls back to JPEG on white', async () => {
    vi.stubGlobal(
      'createImageBitmap',
      vi.fn(async () => ({ width: 300, height: 900, close() {} }))
    );
    const { draw, ctx, toBlob } = stubCanvas(false);
    const out = await canvasReencode(blob(DIRTY_PNG, 'image/png'), { maxEdge: 1600, quality: 0.8 });
    expect([out.width, out.height]).toEqual([300, 900]);
    expect(draw).toHaveBeenCalledWith(expect.anything(), 0, 0, 300, 900);
    expect(toBlob).toHaveBeenLastCalledWith(expect.any(Function), 'image/jpeg', 0.8);
    expect(ctx.fillStyle).toBe('#ffffff');
    expect(out.blob.type).toBe('image/jpeg');
  });

  it('end to end: a GPS-tagged JPEG comes out without EXIF', async () => {
    vi.stubGlobal(
      'createImageBitmap',
      vi.fn(async () => ({ width: 3000, height: 2000, close() {} }))
    );
    stubCanvas(true);
    const out = await prepareImage(blob(DIRTY_JPEG, 'image/jpeg'));
    const sent = await bytesOf(out.blob);
    expect(hasMetadata(sent)).toBe(false);
    expect(has(sent, 'GPS')).toBe(false);
    expect([out.width, out.height]).toEqual([1600, 1067]);
  });
});

// ------------------------------------------------------------------ links

describe('meshpic links', () => {
  it('finds ids with and without https, keeps order, no repeats, max 3', () => {
    expect(findMeshpicIds('look https://meshpic.org/feZ and meshpic.org/HNq.')).toEqual([
      'feZ',
      'HNq',
    ]);
    expect(findMeshpicIds('(https://www.meshpic.org/jMY) https://meshpic.org/jMY')).toEqual([
      'jMY',
    ]);
    expect(
      findMeshpicIds('a meshpic.org/a b meshpic.org/b c meshpic.org/c d meshpic.org/d')
    ).toHaveLength(3);
    expect(findMeshpicIds('HTTPS://MESHPIC.ORG/Ab1')).toEqual(['Ab1']);
  });

  it('ignores look-alikes, site pages and deeper paths', () => {
    for (const text of [
      'https://evilmeshpic.org/abc',
      'https://meshpic.org.evil.com/abc',
      'user@meshpic.org/abc',
      'https://meshpic.org/upload',
      'https://meshpic.org/image/abc',
      'https://meshpic.org/abc/def',
      'https://meshpic.org/abc.png',
      'https://meshpic.org/abc-def',
      'https://meshpic.org/' + 'a'.repeat(33),
      'https://meshpic.org/"><img src=x onerror=alert(1)>',
      'https://meshpic.org/%2e%2e',
      'https://example.org/docs/meshpic.org/demo',
      'https://example.org/?u=meshpic.org/abc',
      'https://example.org/#meshpic.org/abc',
      'ftp://meshpic.org/abc',
      'no link here',
    ]) {
      expect(findMeshpicIds(text), text).toEqual([]);
    }
  });

  it('builds only fixed meshpic.org addresses', () => {
    expect(meshpicPageUrl('feZ')).toBe('https://meshpic.org/feZ');
    expect(meshpicThumbUrl('feZ')).toBe('https://meshpic.org/image/feZ?s=t');
    expect(meshpicImageUrl('feZ')).toBe('https://meshpic.org/image/feZ');
    expect(() => meshpicThumbUrl('../x')).toThrow();
    expect(() => meshpicImageUrl('a/b')).toThrow();
  });
});

// ------------------------------------------------------------------ api

describe('meshpic api client', () => {
  afterEach(() => vi.unstubAllGlobals());

  const fakeResponse = (status: number, body: unknown) => ({
    ok: status >= 200 && status < 300,
    status,
    statusText: '',
    json: async () => body,
  });

  it('posts the cleaned bytes with their type and the keep time', async () => {
    const fetchMock = vi.fn(async () =>
      fakeResponse(200, { short_id: 'feZ', link: 'https://meshpic.org/feZ' })
    );
    vi.stubGlobal('fetch', fetchMock);
    const b = blob(CLEAN_WEBP, 'image/webp');
    const res = await uploadImage(b, 1);
    expect(res.link).toBe('https://meshpic.org/feZ');
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('./api/othex/meshpic/upload?retention_hours=1');
    expect(init.method).toBe('POST');
    expect(init.body).toBe(b);
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('image/webp');
  });

  it.each([
    [413, 'too-big'],
    [415, 'type'],
    [429, 'rate'],
    [502, 'down'],
    [504, 'down'],
    [500, 'other'],
  ])('maps %i to %s', async (status, kind) => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => fakeResponse(status, { detail: 'why' }))
    );
    await expect(uploadImage(blob(CLEAN_WEBP, 'image/webp'), 24)).rejects.toMatchObject({
      kind,
      message: 'why',
    });
  });

  it('says offline when the app cannot be reached', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => Promise.reject(new TypeError('Failed to fetch')))
    );
    const err = await uploadImage(blob(CLEAN_WEBP, 'image/webp'), 24).catch((e: unknown) => e);
    expect(err).toBeInstanceOf(MeshpicApiError);
    expect((err as MeshpicApiError).kind).toBe('offline');
  });

  it('formats time left', () => {
    const now = Date.parse('2026-12-20T12:00:00Z');
    expect(expiresIn('2026-12-20T12:30:00Z', now)).toBe('in 30 min');
    expect(expiresIn('2026-12-20T18:00:00Z', now)).toBe('in 6 hours');
    expect(expiresIn('2026-12-27T12:00:00Z', now)).toBe('in 7 days');
    expect(expiresIn('2026-12-20T11:00:00Z', now)).toBe('expired');
    expect(expiresIn(null, now)).toBe('unknown');
  });
});

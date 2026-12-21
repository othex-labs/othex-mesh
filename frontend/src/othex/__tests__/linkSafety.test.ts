import { describe, expect, it } from 'vitest';

import { safeHref, SAFE_LINK_PROPS, splitSafeLinks } from '../linkSafety';

const ch = (...codes: number[]) => String.fromCodePoint(...codes);
const links = (text: string) =>
  splitSafeLinks(text)
    .filter((p) => p.type === 'link')
    .map((p) => (p.type === 'link' ? p.href : ''));
const linkTexts = (text: string) =>
  splitSafeLinks(text)
    .filter((p) => p.type === 'link')
    .map((p) => p.text);

describe('safeHref: schemes', () => {
  it('accepts plain http and https in any case', () => {
    expect(safeHref('https://example.com/a?b=1#c')).toBe('https://example.com/a?b=1#c');
    expect(safeHref('http://example.com')).toBe('http://example.com/');
    expect(safeHref('HTTPS://Example.COM/Path')).toBe('https://example.com/Path');
    expect(safeHref('hTtP://example.org')).toBe('http://example.org/');
  });

  it('rejects script and data schemes in every spelling', () => {
    for (const bad of [
      'javascript:alert(1)',
      'JaVaScRiPt:alert(1)',
      ' javascript:alert(1)',
      'java\tscript:alert(1)',
      'javascript://example.com/%0aalert(1)',
      'data:text/html,<script>alert(1)</script>',
      'DATA:text/html;base64,PHNjcmlwdD4=',
      'vbscript:msgbox(1)',
      'file:///etc/passwd',
      'ftp://example.com',
      '//example.com',
      'https:example.com',
      'https:/example.com',
    ]) {
      expect(safeHref(bad), bad).toBeNull();
    }
  });

  it('rejects user:pass@ tricks', () => {
    expect(safeHref('https://bank.example@evil.example/')).toBeNull();
    expect(safeHref('https://user:pw@example.com/')).toBeNull();
  });
});

describe('safeHref: lookalike and hidden characters', () => {
  it('rejects hosts with non-ASCII lookalike letters', () => {
    // Cyrillic small a (U+0430) in place of Latin a
    expect(safeHref(`https://p${ch(0x430)}ypal.com/`)).toBeNull();
    // Greek omicron (U+03BF) in place of o
    expect(safeHref(`https://g${ch(0x3bf)}${ch(0x3bf)}gle.com`)).toBeNull();
    // Fullwidth full stop (U+FF0E) and ideographic full stop (U+3002) as dots
    expect(safeHref(`https://example${ch(0xff0e)}com`)).toBeNull();
    expect(safeHref(`https://example${ch(0x3002)}com`)).toBeNull();
    // Fullwidth Latin letters
    expect(safeHref(`https://${ch(0xff45, 0xff58)}ample.com`)).toBeNull();
  });

  it('rejects punycode hosts typed directly', () => {
    expect(safeHref('https://xn--pypal-4ve.com/')).toBeNull();
    expect(safeHref('https://login.xn--pypal-4ve.com/')).toBeNull();
  });

  it('rejects zero-width, bidi and control characters anywhere', () => {
    for (const code of [
      0x200b, 0x200c, 0x200d, 0x200e, 0x202e, 0x2060, 0xfeff, 0x00ad, 0x0000, 0x007f,
    ]) {
      expect(safeHref(`https://exa${ch(code)}mple.com/`), code.toString(16)).toBeNull();
      expect(safeHref(`https://example.com/a${ch(code)}b`), code.toString(16)).toBeNull();
    }
  });

  it('allows non-ASCII in the path (it is percent-encoded, the host is what matters)', () => {
    expect(safeHref(`https://example.com/caf${ch(0xe9)}`)).toBe('https://example.com/caf%C3%A9');
  });
});

describe('splitSafeLinks', () => {
  it('links only real http(s) URLs and keeps the rest as text', () => {
    const parts = splitSafeLinks('see https://example.com/x and javascript:alert(1) ok');
    expect(parts).toEqual([
      { type: 'text', text: 'see ' },
      { type: 'link', text: 'https://example.com/x', href: 'https://example.com/x' },
      { type: 'text', text: ' and javascript:alert(1) ok' },
    ]);
  });

  it('never links data: or javascript: even when they contain http', () => {
    expect(links('javascript:https://example.com')).toEqual([]);
    // The https part after a comma is a real link on its own; the data: prefix never is.
    expect(links('data:text/html,https://example.com')).toEqual(['https://example.com/']);
    expect(links('data:text/html;base64,PHNjcmlwdD4=')).toEqual([]);
    expect(links('JAVASCRIPT://https://example.com')).toEqual([]);
    expect(links('xhttps://example.com')).toEqual([]);
    expect(links('evil.com/https://example.com')).toEqual([]);
  });

  it('leaves trailing punctuation outside the link', () => {
    expect(linkTexts('Go to https://example.com.')).toEqual(['https://example.com']);
    expect(linkTexts('https://example.com/a, then')).toEqual(['https://example.com/a']);
    expect(linkTexts('Really? https://example.com/q?x=1!')).toEqual(['https://example.com/q?x=1']);
    expect(linkTexts('"https://example.com/quoted"')).toEqual(['https://example.com/quoted']);
    expect(linkTexts('end https://example.com/...;:')).toEqual(['https://example.com/']);
  });

  it('balances brackets', () => {
    expect(linkTexts('(see https://example.com/a)')).toEqual(['https://example.com/a']);
    expect(linkTexts('https://en.example.org/wiki/Foo_(bar)')).toEqual([
      'https://en.example.org/wiki/Foo_(bar)',
    ]);
    expect(linkTexts('[https://example.com/x]')).toEqual(['https://example.com/x']);
    expect(linkTexts('(https://en.example.org/wiki/Foo_(bar)).')).toEqual([
      'https://en.example.org/wiki/Foo_(bar)',
    ]);
  });

  it('stops at angle brackets and quotes so markup cannot ride along', () => {
    expect(linkTexts('<https://example.com/a>')).toEqual(['https://example.com/a']);
    expect(links('https://example.com/"onmouseover="alert(1)')).toEqual(['https://example.com/']);
  });

  it('finds several links and keeps text order', () => {
    const parts = splitSafeLinks('a https://one.example b http://two.example/c');
    expect(parts.map((p) => p.text).join('')).toBe('a https://one.example b http://two.example/c');
    expect(links('a https://one.example b http://two.example/c')).toEqual([
      'https://one.example/',
      'http://two.example/c',
    ]);
  });

  it('keeps a lookalike URL as plain text', () => {
    const text = `login at https://p${ch(0x430)}ypal.com now`;
    expect(splitSafeLinks(text)).toEqual([{ type: 'text', text }]);
  });

  it('returns plain text unchanged when there is nothing to link', () => {
    expect(splitSafeLinks('hello mesh')).toEqual([{ type: 'text', text: 'hello mesh' }]);
    expect(splitSafeLinks('')).toEqual([]);
  });

  it('links open in a new tab without an opener', () => {
    expect(SAFE_LINK_PROPS).toEqual({ target: '_blank', rel: 'noopener noreferrer' });
  });
});

// Othex 1.1: bare meshpic links, as radios usually send them.
describe('bare meshpic.org links', () => {
  it('a bare meshpic.org/id becomes a link to the https page', () => {
    expect(links('pic meshpic.org/feZ here')).toEqual(['https://meshpic.org/feZ']);
    expect(linkTexts('see www.meshpic.org/HNq.')).toEqual(['www.meshpic.org/HNq']);
    expect(links('see www.meshpic.org/HNq.')).toEqual(['https://meshpic.org/HNq']);
    const parts = splitSafeLinks('a meshpic.org/feZ b');
    expect(parts.map((p) => p.text).join('')).toBe('a meshpic.org/feZ b');
  });

  it('keeps https links as they were and mixes both in order', () => {
    expect(links('https://meshpic.org/feZ and meshpic.org/HNq')).toEqual([
      'https://meshpic.org/feZ',
      'https://meshpic.org/HNq',
    ]);
  });

  it('leaves look-alikes, site pages and longer paths as text', () => {
    expect(links('evilmeshpic.org/abc')).toEqual([]);
    expect(links('meshpic.org/upload')).toEqual([]);
    expect(links('meshpic.org/abc/x')).toEqual([]);
    expect(links('meshpic.org/abc.png')).toEqual([]);
    expect(links('user@meshpic.org/abc')).toEqual([]);
    expect(links('meshpic.org/')).toEqual([]);
  });
});

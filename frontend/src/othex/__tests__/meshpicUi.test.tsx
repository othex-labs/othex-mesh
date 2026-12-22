import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { MessageInput } from '../../components/MessageInput';
import { MessageList } from '../../components/MessageList';
import type { Message } from '../../types';
import { MeshpicPreviews } from '../meshpic/MeshpicPreviews';
import { MeshpicSettings } from '../meshpic/MeshpicSettings';
import { MyUploads } from '../meshpic/MyUploads';
import { afterTitle, errorLine, MeshpicSheet, privacyLine } from '../meshpic/MeshpicSheet';
import {
  getMeshpicPrefs,
  MESHPIC_PREFS_KEY,
  resetMeshpicPrefsCache,
  setMeshpicPrefs,
} from '../meshpic/prefs';
import type { PreparedImage } from '../meshpic/prepareImage';
import { insertLink } from '../meshpic/useMeshpicComposer';

const h = vi.hoisted(() => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    message: vi.fn(),
    info: vi.fn(),
  },
  prepare: vi.fn(),
}));

vi.mock('../../components/ui/sonner', () => ({ toast: h.toast }));
vi.mock('../RadioPicker', () => ({ RadioPicker: () => null }));
vi.mock('../HeardBy', () => ({ HeardBy: () => null }));
vi.mock('../meshpic/prepareImage', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../meshpic/prepareImage')>()),
  prepareImage: h.prepare,
}));

const WEBP = new Uint8Array([0x52, 0x49, 0x46, 0x46, 4, 0, 0, 0, 0x57, 0x45, 0x42, 0x50]);
const prepared = (): PreparedImage => ({
  blob: new Blob([WEBP], { type: 'image/webp' }),
  type: 'image/webp',
  width: 1600,
  height: 1200,
  animated: false,
  originalBytes: 4_000_000,
});
const photo = () =>
  new File([new Uint8Array([0xff, 0xd8, 0xff, 0xe1])], 'IMG_20261220_home.jpg', {
    type: 'image/jpeg',
  });

function fakeResponse(status: number, body: unknown) {
  return { ok: status >= 200 && status < 300, status, statusText: '', json: async () => body };
}

function clipboard(file: File | null, text = '') {
  return {
    items: file ? [{ kind: 'file', type: file.type, getAsFile: () => file }] : [],
    files: file ? [file] : [],
    types: file ? ['Files'] : ['text/plain'],
    getData: (t: string) => (t === 'text/plain' ? text : ''),
  };
}

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  resetMeshpicPrefsCache();
  h.prepare.mockImplementation(async () => prepared());
  fetchMock = vi.fn(async (url: string) => {
    if (String(url).includes('/uploads')) return fakeResponse(200, { uploads: [] });
    return fakeResponse(200, {
      short_id: 'feZ',
      link: 'https://meshpic.org/feZ',
      expires_at: '2026-12-21T12:00:00Z',
      retention_hours: 24,
      retention_applied: true,
      bytes: 12,
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  URL.createObjectURL = vi.fn(() => 'blob:preview');
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderComposer(type: 'channel' | 'contact' = 'channel') {
  render(
    <MessageInput
      onSend={vi.fn(async () => {})}
      disabled={false}
      conversationType={type}
      senderName="Me"
      placeholder="Type a message..."
    />
  );
  return screen.getByRole('textbox', { name: 'Type a message...' }) as HTMLTextAreaElement;
}

function typeText(el: HTMLTextAreaElement, value: string, caret = value.length) {
  fireEvent.change(el, { target: { value } });
  el.setSelectionRange(caret, caret);
}

const uploadCalls = () => fetchMock.mock.calls.filter(([u]) => String(u).includes('/upload?'));

// ------------------------------------------------------------------ link insertion

describe('insertLink', () => {
  const L = 'https://meshpic.org/feZ';
  it('adds spaces only where needed and puts the caret after the link', () => {
    expect(insertLink('', 0, 0, L)).toEqual({ text: `${L} `, caret: L.length + 1 });
    expect(insertLink('hello world', 5, 5, L)).toEqual({
      text: `hello ${L} world`,
      caret: 6 + L.length,
    });
    expect(insertLink('hello ', 6, 6, L)).toEqual({ text: `hello ${L} `, caret: 7 + L.length });
    expect(insertLink('see:x', 4, 5, L).text).toBe(`see: ${L} `); // replaces the selection
    expect(insertLink('abc', 99, 99, L).text).toBe(`abc ${L} `); // out-of-range caret clamps
  });
});

// ------------------------------------------------------------------ composer

describe('composer: paste, drop and the image button', () => {
  it('pasting an image opens the sheet; Upload puts the link at the caret without sending', async () => {
    const onSend = vi.fn(async () => {});
    render(
      <MessageInput onSend={onSend} disabled={false} conversationType="channel" senderName="Me" />
    );
    const el = screen.getByRole('textbox') as HTMLTextAreaElement;
    typeText(el, 'hello world', 5);

    const paste = fireEvent.paste(el, { clipboardData: clipboard(photo()) });
    expect(paste).toBe(false); // default paste prevented
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Send an image')).toBeTruthy();
    await within(dialog).findByAltText('The image to upload');
    expect(within(dialog).getByTestId('meshpic-privacy').textContent).toBe(
      'Uploads to meshpic.org. Anyone with the link can see it. Deleted after 1 day.'
    );

    fireEvent.click(within(dialog).getByRole('button', { name: 'Upload' }));
    await waitFor(() => expect(el.value).toBe('hello https://meshpic.org/feZ world'));
    expect(onSend).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).toBeNull();
    // the file name never leaves the browser; the cleaned blob is what is sent
    const [url, init] = uploadCalls()[0] as [string, RequestInit];
    expect(url).toContain('retention_hours=24');
    expect(init.body).toBeInstanceOf(Blob);
    expect(String(url)).not.toContain('IMG_');
    // byte counter follows the new text (channel limit 160 - "Me" - 2 = 156)
    expect(screen.getAllByText(`${new TextEncoder().encode(el.value).length}/156`).length).toBe(1);
    await waitFor(() => expect(h.toast.success).toHaveBeenCalled());
  });

  it('a paste with text in it stays a normal text paste', () => {
    const el = renderComposer();
    const paste = fireEvent.paste(el, { clipboardData: clipboard(photo(), 'copied words') });
    expect(paste).toBe(true);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('a plain text paste is left alone', () => {
    const el = renderComposer();
    expect(fireEvent.paste(el, { clipboardData: clipboard(null, 'hi') })).toBe(true);
  });

  it('dropping an image opens the sheet; dropping a non-image says why', async () => {
    const el = renderComposer();
    const pdf = new File(['%PDF'], 'a.pdf', { type: 'application/pdf' });
    fireEvent.drop(el, { dataTransfer: { ...clipboard(null), files: [pdf], items: [] } });
    expect(h.toast.error).toHaveBeenCalledWith('Not an image that can be sent', expect.anything());
    fireEvent.drop(el, { dataTransfer: clipboard(photo()) });
    expect(await screen.findByRole('dialog')).toBeTruthy();
  });

  it('the image button opens a picker for images (camera or gallery)', async () => {
    renderComposer();
    const button = screen.getByRole('button', { name: 'Add an image' });
    const input = screen.getByTestId('meshpic-file-input') as HTMLInputElement;
    expect(input.accept).toBe('image/jpeg,image/png,image/gif,image/webp');
    expect(input.hasAttribute('capture')).toBe(false); // lets the device offer camera and gallery
    const click = vi.spyOn(input, 'click');
    fireEvent.click(button);
    expect(click).toHaveBeenCalled();
    fireEvent.change(input, { target: { files: [photo()] } });
    expect(await screen.findByRole('dialog')).toBeTruthy();
  });

  it('warns when the link makes the message too long, and still keeps everything', async () => {
    const el = renderComposer();
    const long = 'x'.repeat(140);
    typeText(el, long);
    fireEvent.paste(el, { clipboardData: clipboard(photo()) });
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByAltText('The image to upload');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Upload' }));
    await waitFor(() => expect(el.value).toBe(`${long} https://meshpic.org/feZ `));
    await waitFor(() =>
      expect(h.toast.warning).toHaveBeenCalledWith(
        'Link added, but the message is too long',
        expect.objectContaining({ description: expect.stringContaining('of 156 bytes') })
      )
    );
  });

  it('an upload error keeps the draft and the sheet, with a clear message', async () => {
    fetchMock.mockImplementation(async () =>
      fakeResponse(413, { detail: 'meshpic.org says the image is too large (max 10 MB).' })
    );
    const el = renderComposer();
    typeText(el, 'my draft');
    fireEvent.paste(el, { clipboardData: clipboard(photo()) });
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByAltText('The image to upload');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Upload' }));
    await within(dialog).findByRole('alert');
    expect(h.toast.error).toHaveBeenCalledWith('Image too big', expect.anything());
    expect(within(dialog).getByRole('button', { name: 'Try again' })).toBeTruthy();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(el.value).toBe('my draft');
  });

  it.each([
    [async () => Promise.reject(new TypeError('Failed to fetch')), 'Offline'],
    [
      async () => fakeResponse(504, { detail: 'Could not reach meshpic.org.' }),
      'meshpic.org is not answering',
    ],
    [async () => fakeResponse(415, {}), 'Not an image that can be sent'],
    [async () => fakeResponse(429, {}), 'Too many uploads'],
  ])('maps failures to toasts (%#)', async (impl, title) => {
    fetchMock.mockImplementation(impl);
    const el = renderComposer();
    typeText(el, 'keep me');
    fireEvent.paste(el, { clipboardData: clipboard(photo()) });
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByAltText('The image to upload');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Upload' }));
    await waitFor(() => expect(h.toast.error).toHaveBeenCalledWith(title, expect.anything()));
    expect(el.value).toBe('keep me');
  });

  it('a file that cannot be prepared never reaches the network', async () => {
    const { PrepareError } = await import('../meshpic/prepareImage');
    h.prepare.mockImplementation(async () => {
      throw new PrepareError('too-big', 'This animated GIF is over 10 MB.');
    });
    const el = renderComposer();
    fireEvent.paste(el, { clipboardData: clipboard(photo()) });
    await waitFor(() =>
      expect(h.toast.error).toHaveBeenCalledWith('Image too big', expect.anything())
    );
    expect(uploadCalls()).toHaveLength(0);
    expect(screen.getByRole('button', { name: 'Upload' })).toHaveProperty('disabled', true);
  });

  it('no image button on the raw packet view', () => {
    render(<MessageInput onSend={vi.fn()} disabled={false} conversationType="raw" />);
    expect(screen.queryByRole('button', { name: 'Add an image' })).toBeNull();
  });
});

// ------------------------------------------------------------------ sheet

describe('MeshpicSheet', () => {
  it('changes the privacy line with the keep time and sends the choice', async () => {
    const onUploaded = vi.fn();
    render(
      <MeshpicSheet file={photo()} onClose={vi.fn()} onUploaded={onUploaded} prepare={h.prepare} />
    );
    await screen.findByAltText('The image to upload');
    expect(screen.getByText(/1600 x 1200/).textContent).toContain(
      'Location and camera details removed'
    );
    expect((screen.getByRole('radio', { name: '1 day' }) as HTMLInputElement).checked).toBe(true);
    fireEvent.click(screen.getByRole('radio', { name: '1 h' }));
    expect(screen.getByTestId('meshpic-privacy').textContent).toBe(privacyLine(1));
    expect(privacyLine(1)).toBe(
      'Uploads to meshpic.org. Anyone with the link can see it. Deleted after 1 hour.'
    );
    fireEvent.click(screen.getByRole('radio', { name: '7 days' }));
    expect(screen.getByTestId('meshpic-privacy').textContent).toContain('Deleted after 7 days.');
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));
    await waitFor(() => expect(onUploaded).toHaveBeenCalled());
    expect(String(uploadCalls()[0][0])).toContain('retention_hours=168');
  });

  it('Cancel closes without uploading', async () => {
    const onClose = vi.fn();
    render(
      <MeshpicSheet file={photo()} onClose={onClose} onUploaded={vi.fn()} prepare={h.prepare} />
    );
    await screen.findByAltText('The image to upload');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onClose).toHaveBeenCalled();
    expect(uploadCalls()).toHaveLength(0);
  });

  it('a new pick never shows the last, already revoked preview', async () => {
    const props = { onClose: vi.fn(), onUploaded: vi.fn(), prepare: h.prepare };
    const { rerender } = render(<MeshpicSheet file={photo()} {...props} />);
    await screen.findByAltText('The image to upload');
    rerender(<MeshpicSheet file={null} {...props} />);
    h.prepare.mockImplementationOnce(() => new Promise(() => {}));
    rerender(<MeshpicSheet file={photo()} {...props} />);
    expect(screen.queryByAltText('The image to upload')).toBeNull();
    expect(screen.getByText('Getting the image ready...')).toBeTruthy();
  });

  it('lists my uploads with time left and deletes on a second tap', async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'DELETE') return fakeResponse(200, { deleted: true, gone: false });
      return fakeResponse(200, {
        uploads: [
          {
            short_id: 'feZ',
            link: 'https://meshpic.org/feZ',
            expires_at: new Date(Date.now() + 5 * 3600_000).toISOString(),
            retention_hours: 6,
            image_count: 1,
            view_count: 2,
          },
        ],
      });
    });
    render(
      <MeshpicSheet file={photo()} onClose={vi.fn()} onUploaded={vi.fn()} prepare={h.prepare} />
    );
    fireEvent.click(await screen.findByRole('button', { name: 'My uploads' }));
    expect(await screen.findByText('meshpic.org/feZ')).toBeTruthy();
    expect(screen.getByText('Expires in 5 hours · 2 views')).toBeTruthy();
    // Tap to load is the default: the thumbnail waits for a tap.
    expect(screen.queryByTestId('upload-thumb')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show the image for meshpic.org/feZ' }));
    expect(screen.getByTestId('upload-thumb').getAttribute('src')).toBe(
      'https://meshpic.org/image/feZ?s=t'
    );
    fireEvent.click(screen.getByRole('button', { name: 'Delete https://meshpic.org/feZ' }));
    expect(fetchMock.mock.calls.some(([, i]) => (i as RequestInit)?.method === 'DELETE')).toBe(
      false
    );
    fireEvent.click(
      screen.getByRole('button', { name: 'Tap again to delete https://meshpic.org/feZ' })
    );
    await waitFor(() => expect(screen.queryByText('meshpic.org/feZ')).toBeNull());
    const del = fetchMock.mock.calls.find(([, i]) => (i as RequestInit)?.method === 'DELETE')!;
    expect(del[0]).toBe('./api/othex/meshpic/uploads/feZ');
    expect(h.toast.success).toHaveBeenCalledWith(expect.stringContaining('no longer works'));
  });

  it('a delete meshpic could not find is not called deleted; a cut list says so', async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'DELETE') return fakeResponse(200, { deleted: false, gone: true });
      return fakeResponse(200, {
        truncated: true,
        uploads: [
          {
            short_id: 'feZ',
            link: 'https://meshpic.org/feZ',
            expires_at: null,
            retention_hours: null,
            image_count: 1,
            view_count: null,
          },
        ],
      });
    });
    render(<MyUploads />);
    expect(await screen.findByText(/Showing the newest uploads only/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Delete https://meshpic.org/feZ' }));
    fireEvent.click(
      screen.getByRole('button', { name: 'Tap again to delete https://meshpic.org/feZ' })
    );
    await waitFor(() => expect(h.toast.info).toHaveBeenCalled());
    expect(h.toast.info.mock.calls[0][0]).toBe('meshpic.org did not find it');
    expect(h.toast.success).not.toHaveBeenCalled();
  });

  it('cancelling a running upload says where to find it if it got through', async () => {
    fetchMock.mockImplementation(
      (_url: string, init?: RequestInit) =>
        new Promise((_resolve, reject) => {
          init?.signal?.addEventListener('abort', () =>
            reject(new DOMException('aborted', 'AbortError'))
          );
        })
    );
    const onClose = vi.fn();
    render(
      <MeshpicSheet file={photo()} onClose={onClose} onUploaded={vi.fn()} prepare={h.prepare} />
    );
    await screen.findByAltText('The image to upload');
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));
    await screen.findByRole('button', { name: 'Uploading...' });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onClose).toHaveBeenCalled();
    expect(h.toast.info).toHaveBeenCalledWith(
      'Upload stopped',
      expect.objectContaining({ description: expect.stringContaining('My uploads') })
    );
  });
});

// ------------------------------------------------------------------ previews

describe('inline previews', () => {
  it('waits for a tap by default, then loads the small image from meshpic without a referrer', () => {
    render(<MeshpicPreviews text="pic https://meshpic.org/feZ" />);
    expect(document.querySelector('img')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show image from meshpic.org/feZ' }));
    const img = screen.getByAltText('Image from meshpic.org/feZ') as HTMLImageElement;
    expect(img.getAttribute('src')).toBe('https://meshpic.org/image/feZ?s=t');
    expect(img.getAttribute('referrerpolicy')).toBe('no-referrer');
  });

  it('loads automatically when the setting says so', () => {
    setMeshpicPrefs({ autoLoad: true });
    render(<MeshpicPreviews text="a meshpic.org/feZ b meshpic.org/HNq" />);
    expect(screen.getAllByRole('img')).toHaveLength(2);
    expect(screen.queryByText('Show image')).toBeNull();
    expect(screen.getByAltText('Image 1 from meshpic.org/feZ')).toBeTruthy();
    expect(screen.getByAltText('Image 2 from meshpic.org/HNq')).toBeTruthy();
    expect(screen.getByText('Image 2')).toBeTruthy();
  });

  it('tapping the preview opens the full-size image', () => {
    setMeshpicPrefs({ autoLoad: true });
    render(<MeshpicPreviews text="meshpic.org/feZ" />);
    fireEvent.click(screen.getByRole('button', { name: 'Open image full size (meshpic.org/feZ)' }));
    const full = screen.getByAltText('Image from meshpic.org/feZ, full size');
    expect(full.getAttribute('src')).toBe('https://meshpic.org/image/feZ');
    const link = screen.getByRole('link', { name: 'Open on meshpic.org' });
    expect(link.getAttribute('href')).toBe('https://meshpic.org/feZ');
    expect(link.getAttribute('rel')).toContain('noreferrer');
  });

  it('a broken or expired image says so', () => {
    setMeshpicPrefs({ autoLoad: true });
    render(<MeshpicPreviews text="meshpic.org/feZ" />);
    fireEvent.error(screen.getByRole('img'));
    expect(screen.getByText(/Image not available/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry image' }));
    expect(screen.queryByText(/not available/)).toBeNull();
    expect(screen.getByRole('img')).toBeTruthy();
  });

  it('each of several images fails and retries on its own', () => {
    setMeshpicPrefs({ autoLoad: true });
    render(<MeshpicPreviews text="meshpic.org/feZ meshpic.org/HNq" />);
    fireEvent.error(screen.getByAltText('Image 2 from meshpic.org/HNq'));
    expect(screen.getByText(/Image 2 not available/)).toBeTruthy();
    expect(screen.getByAltText('Image 1 from meshpic.org/feZ')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Retry image 2' }));
    expect(screen.getByAltText('Image 2 from meshpic.org/HNq')).toBeTruthy();
  });

  it('renders nothing for other links and for look-alikes', () => {
    const { container } = render(
      <MeshpicPreviews text='https://example.com/x https://evilmeshpic.org/abc https://meshpic.org/"><svg onload=alert(1)>' />
    );
    expect(container.innerHTML).toBe('');
  });

  it('in the message list the text stays as text and the preview sits under it', () => {
    const message: Message = {
      id: 1,
      type: 'CHAN',
      conversation_key: 'C3B889530D4F02DB5662EA13C417F530',
      text: 'Alice: look https://meshpic.org/feZ',
      sender_timestamp: 1700000000,
      received_at: 1700000001,
      paths: null,
      txt_type: 0,
      signature: null,
      sender_key: null,
      outgoing: false,
      acked: 0,
      sender_name: null,
    };
    render(<MessageList messages={[message]} contacts={[]} loading={false} />);
    const textBox = document.querySelector('.select-text') as HTMLElement;
    expect(textBox.textContent).toContain('https://meshpic.org/feZ');
    const previews = screen.getByTestId('meshpic-previews');
    expect(textBox.contains(previews)).toBe(false);
    expect(within(previews).getByText('Show image')).toBeTruthy();
  });
});

// ------------------------------------------------------------------ settings

describe('Settings > Images', () => {
  it('defaults to tap-to-load and saves the choice on this device', async () => {
    render(<MeshpicSettings />);
    const tap = screen.getByRole('radio', { name: /Tap to load/ }) as HTMLInputElement;
    const auto = screen.getByRole('radio', { name: /Load automatically/ }) as HTMLInputElement;
    expect(tap.checked).toBe(true);
    fireEvent.click(auto);
    expect(getMeshpicPrefs().autoLoad).toBe(true);
    expect(JSON.parse(window.localStorage.getItem(MESHPIC_PREFS_KEY)!)).toEqual({ autoLoad: true });
    await act(async () => {});
    expect(await screen.findByText(/None right now/)).toBeTruthy();
  });

  it('ignores junk in storage', () => {
    window.localStorage.setItem(MESHPIC_PREFS_KEY, '{"autoLoad":"yes"}');
    resetMeshpicPrefsCache();
    expect(getMeshpicPrefs().autoLoad).toBe(false);
  });
});

describe('sheet error text', () => {
  it('does not repeat the title', () => {
    const t = 'meshpic.org is not answering';
    expect(afterTitle(t, 'meshpic.org is not answering. Try again later.')).toBe(
      'Try again later.'
    );
    expect(errorLine(t, 'meshpic.org is not answering. Try again later.')).toBe(
      'meshpic.org is not answering. Try again later.'
    );
    expect(errorLine('Image too big', 'Over 10 MB.')).toBe('Image too big: Over 10 MB.');
    expect(errorLine('Offline', 'offline')).toBe('Offline.');
  });
});

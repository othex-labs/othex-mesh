import { afterEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';

import { ReadOnlyBanner } from '../ReadOnlyBanner';
import { _resetCapabilitiesForTests } from '../capabilities';

const TEXT = 'Listen only: the radio is connected read-only. Sending is off.';

function mockStatus(body: unknown, ok = true) {
  const fetchMock = vi.fn().mockResolvedValue({ ok, json: () => Promise.resolve(body) });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('ReadOnlyBanner', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    _resetCapabilitiesForTests(); // the status store lives at module level
  });

  it('shows the calm notice when the server is read-only', async () => {
    const fetchMock = mockStatus({ read_only: true, blocked_commands: [] });
    render(<ReadOnlyBanner />);
    expect(await screen.findByText(TEXT)).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(TEXT);
    expect(fetchMock).toHaveBeenCalledWith('./api/othex/status', expect.anything());
  });

  it('stays hidden when sending is allowed', async () => {
    const fetchMock = mockStatus({ read_only: false });
    const { container } = render(<ReadOnlyBanner />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('stays hidden when the status call fails', async () => {
    const fetchMock = mockStatus({ detail: 'nope' }, false);
    const { container } = render(<ReadOnlyBanner />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

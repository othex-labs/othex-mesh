import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { NewMessageModal } from '../../components/NewMessageModal';

const original = window.matchMedia;

function setSmallScreen(small: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: (query: string) => ({
      matches: small && query.includes('max-width: 767px'),
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
}

function renderModal(overrides: Partial<Parameters<typeof NewMessageModal>[0]> = {}) {
  const props = {
    open: true,
    undecryptedCount: 0,
    onClose: vi.fn(),
    onCreateContact: vi.fn().mockResolvedValue(undefined),
    onCreateChannel: vi.fn().mockResolvedValue(undefined),
    onCreateHashtagChannel: vi.fn().mockResolvedValue(undefined),
    onBulkAddHashtagChannels: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
  render(<NewMessageModal {...props} />);
  return props;
}

describe('New conversation on small screens', () => {
  beforeEach(() => setSmallScreen(true));
  afterEach(() => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: original,
    });
  });

  it('starts with three stacked choices, then the form, with a way back', () => {
    const props = renderModal();
    const choices = screen.getByTestId('new-conversation-choices');
    expect(
      Array.from(choices.querySelectorAll('button')).map((b) => b.getAttribute('aria-label'))
    ).toEqual(['Hashtag channel', 'Private channel', 'Contact']);
    expect(screen.queryByRole('button', { name: 'Create' })).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Hashtag channel' }));
    fireEvent.change(screen.getByPlaceholderText('channel-name'), {
      target: { value: 'ridge' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Create' }));
    expect(props.onCreateHashtagChannel).toHaveBeenCalledWith('#ridge', false);
  });

  it('goes back to the choices', () => {
    renderModal();
    fireEvent.click(screen.getByRole('button', { name: 'Contact' }));
    expect(screen.getByPlaceholderText('Contact name')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Other choices' }));
    expect(screen.getByTestId('new-conversation-choices')).toBeInTheDocument();
  });

  it('opens straight on the form for a linked channel', () => {
    renderModal({ prefillRequest: { tab: 'hashtag', hashtagName: 'ridge', nonce: 1 } });
    expect(screen.queryByTestId('new-conversation-choices')).toBeNull();
    expect(screen.getByPlaceholderText('channel-name')).toHaveValue('ridge');
  });

  it('keeps one filled primary button', () => {
    renderModal();
    fireEvent.click(screen.getByRole('button', { name: 'Hashtag channel' }));
    const filled = screen
      .getAllByRole('button')
      .filter((b) => b.className.includes('--othex-button)'));
    expect(filled.map((b) => b.textContent)).toEqual(['Create']);
  });
});

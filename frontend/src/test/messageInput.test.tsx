/**
 * Tests for MessageInput component.
 *
 * Verifies character/byte limit calculation, warning states, and send button
 * behavior for both DM and channel conversations.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';

import { MessageInput } from '../components/MessageInput';
import { toast } from '../components/ui/sonner';

// Mock sonner (toast)
vi.mock('../components/ui/sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

const mockToast = toast as unknown as {
  success: ReturnType<typeof vi.fn>;
  error: ReturnType<typeof vi.fn>;
};

const textEncoder = new TextEncoder();

function byteLen(s: string): number {
  return textEncoder.encode(s).length;
}

describe('MessageInput', () => {
  const onSend = vi.fn().mockResolvedValue(undefined);

  beforeEach(() => {
    vi.clearAllMocks();
  });

  function renderInput(props: {
    conversationType?: 'contact' | 'channel' | 'raw';
    senderName?: string;
    shortestSenderName?: string;
    disabled?: boolean;
  }) {
    return render(
      <MessageInput
        onSend={onSend}
        disabled={props.disabled ?? false}
        conversationType={props.conversationType}
        senderName={props.senderName}
        shortestSenderName={props.shortestSenderName}
        placeholder="Type a message..."
      />
    );
  }

  function getInput() {
    return screen.getByPlaceholderText('Type a message...') as HTMLTextAreaElement;
  }

  function getSendButton() {
    return screen.getByRole('button', { name: /send/i }) as HTMLButtonElement;
  }

  describe('send button state', () => {
    it('is disabled when text is empty', () => {
      renderInput({ conversationType: 'contact' });
      expect(getSendButton()).toBeDisabled();
    });

    it('is enabled when text is entered', () => {
      renderInput({ conversationType: 'contact' });
      fireEvent.change(getInput(), { target: { value: 'Hello' } });
      expect(getSendButton()).toBeEnabled();
    });

    it('is disabled when whitespace-only', () => {
      renderInput({ conversationType: 'contact' });
      fireEvent.change(getInput(), { target: { value: '   ' } });
      expect(getSendButton()).toBeDisabled();
    });

    it('is disabled when disabled prop is true', () => {
      renderInput({ conversationType: 'contact', disabled: true });
      fireEvent.change(getInput(), { target: { value: 'Hello' } });
      expect(getSendButton()).toBeDisabled();
    });
  });

  describe('byte counter display', () => {
    it('shows byte counter for DM conversations', () => {
      renderInput({ conversationType: 'contact' });
      fireEvent.change(getInput(), { target: { value: 'Hello' } });

      // Should show "5/156" somewhere (DM hard limit = 156)
      expect(screen.getByText(/5\/156/)).toBeTruthy();
    });

    it('renders one counter at every size, in a capped composer (1.2.0)', () => {
      renderInput({ conversationType: 'contact' });
      fireEvent.change(getInput(), { target: { value: 'Hello' } });
      expect(screen.getAllByText(/5\/156/)).toHaveLength(1);
      expect(screen.getAllByTestId('composer-count')).toHaveLength(1);
      expect(getInput().style.minHeight).toBe('44px');
      expect(getInput().closest('form')!.className).toContain('max-w-[1200px]');
    });

    it('has no divider line above the composer', () => {
      renderInput({ conversationType: 'channel' });
      expect(getInput().closest('form')!.className).not.toMatch(/(^|\s)(border-[tb]|border)(\s|$)/);
    });

    it('shows byte counter for channel conversations', () => {
      renderInput({ conversationType: 'channel', senderName: 'MyNode' });
      fireEvent.change(getInput(), { target: { value: 'Hello' } });

      // Channel hard limit = 160 - byteLen("MyNode") - 2 = 160 - 6 - 2 = 152
      expect(screen.getByText(/5\/152/)).toBeTruthy();
    });

    it('does not show byte counter for raw conversations', () => {
      renderInput({ conversationType: 'raw' });
      fireEvent.change(getInput(), { target: { value: 'Hello' } });

      // No counter should be visible
      expect(screen.queryByText(/\/\d+/)).toBeNull();
    });

    it('accounts for multi-byte characters in byte count', () => {
      renderInput({ conversationType: 'contact' });
      // Emoji: "🥝" is 4 bytes in UTF-8
      fireEvent.change(getInput(), { target: { value: '🥝' } });
      const bytes = byteLen('🥝'); // Should be 4
      expect(bytes).toBe(4);
      expect(screen.getByText(new RegExp(`${bytes}/156`))).toBeTruthy();
    });
  });

  describe('channel limit adjusts for sender name', () => {
    it('reduces limit based on sender name byte length', () => {
      // Sender name "LongNodeName" = 12 bytes + 2 for ": " = 14 overhead
      // Hard limit = 160 - 14 = 146
      renderInput({ conversationType: 'channel', senderName: 'LongNodeName' });
      fireEvent.change(getInput(), { target: { value: 'x' } });
      expect(screen.getByText(/1\/146/)).toBeTruthy();
    });

    it('calls a channel message too long only when the server would refuse it', () => {
      renderInput({ conversationType: 'channel', senderName: 'LongNodeName' });
      fireEvent.change(getInput(), { target: { value: 'x'.repeat(146) } });
      expect(screen.queryByText(/Too long for one message/)).toBeNull();
      fireEvent.change(getInput(), { target: { value: 'x'.repeat(147) } });
      expect(screen.getAllByText(/Too long for one message/).length).toBeGreaterThan(0);
    });

    it('counts no name for a radio that has none', () => {
      renderInput({ conversationType: 'channel', senderName: '' });
      fireEvent.change(getInput(), { target: { value: 'x'.repeat(158) } });
      expect(screen.queryByText(/Too long for one message/)).toBeNull();
      fireEvent.change(getInput(), { target: { value: 'x'.repeat(159) } });
      expect(screen.getAllByText(/Too long for one message/).length).toBeGreaterThan(0);
    });

    it('uses default 10-byte name when sender name is absent', () => {
      // Default: 10 bytes + 2 = 12 overhead. Hard limit = 160 - 12 = 148
      renderInput({ conversationType: 'channel' });
      fireEvent.change(getInput(), { target: { value: 'x' } });
      expect(screen.getByText(/1\/148/)).toBeTruthy();
    });

    it('handles multi-byte sender names correctly', () => {
      // "🥝Node" = 4 + 4 = 8 bytes name + 2 separator = 10 overhead
      // Hard limit = 160 - 10 = 150
      const senderName = '🥝Node';
      const nameBytes = byteLen(senderName);
      const expectedLimit = 160 - nameBytes - 2;
      renderInput({ conversationType: 'channel', senderName });
      fireEvent.change(getInput(), { target: { value: 'x' } });
      expect(screen.getByText(new RegExp(`1/${expectedLimit}`))).toBeTruthy();
    });
  });

  describe('warning states', () => {
    it('shows warning text when exceeding DM warning threshold', () => {
      renderInput({ conversationType: 'contact' });
      // DM warning threshold = 140 bytes
      const text = 'x'.repeat(141);
      fireEvent.change(getInput(), { target: { value: text } });
      // One counter row at every size (1.2.0)
      expect(screen.getAllByText(/May not get past several repeaters/)).toHaveLength(1);
    });

    it('says when a direct message is over the 156 bytes the server takes', () => {
      renderInput({ conversationType: 'contact' });
      fireEvent.change(getInput(), { target: { value: 'x'.repeat(156) } });
      expect(screen.queryByText(/Too long for one message/)).toBeNull();
      fireEvent.change(getInput(), { target: { value: 'x'.repeat(157) } });
      // One counter row at every size (1.2.0)
      expect(screen.getAllByText(/Too long for one message/)).toHaveLength(1);
    });

    it('shows no warning for short messages', () => {
      renderInput({ conversationType: 'contact' });
      fireEvent.change(getInput(), { target: { value: 'Hello' } });
      expect(screen.queryByText(/cut off/)).toBeNull();
      expect(screen.queryByText(/several repeaters/)).toBeNull();
    });
  });

  describe('a text over the limit is not sent', () => {
    function send(text: string) {
      fireEvent.change(getInput(), { target: { value: text } });
      fireEvent.keyDown(getInput(), { key: 'Enter' });
      fireEvent.click(getSendButton());
    }

    it('keeps a direct message over 156 bytes in the box', () => {
      renderInput({ conversationType: 'contact' });
      const text = 'x'.repeat(157);
      send(text);
      expect(onSend).not.toHaveBeenCalled();
      expect(getInput().value).toBe(text);
      expect(getSendButton()).toBeDisabled();
      expect(getSendButton().title).toContain('Too long for one message');
    });

    it('sends one of exactly 156 bytes, spaces around it not counted', () => {
      renderInput({ conversationType: 'contact' });
      send(` ${'x'.repeat(156)}  `);
      expect(onSend).toHaveBeenCalledTimes(1);
    });

    it("counts the sender's name on a channel", () => {
      renderInput({ conversationType: 'channel', senderName: 'Alice' }); // "Alice: " takes 7
      send('x'.repeat(154));
      expect(onSend).not.toHaveBeenCalled();
      send('x'.repeat(153));
      expect(onSend).toHaveBeenCalledTimes(1);
    });

    it('stops only what is too long for every radio when one of several may send', () => {
      renderInput({ conversationType: 'channel', senderName: 'Alice', shortestSenderName: 'Al' });
      send('x'.repeat(157));
      expect(onSend).not.toHaveBeenCalled();
      expect(screen.getAllByText('Too long for one message').length).toBeGreaterThan(0);
      fireEvent.change(getInput(), { target: { value: 'x'.repeat(156) } });
      expect(screen.getAllByText('May be too long for one message').length).toBeGreaterThan(0);
      expect(getSendButton()).toBeEnabled();
      send('x'.repeat(156));
      expect(onSend).toHaveBeenCalledTimes(1);
    });

    it('leaves it to the server while that name is not known', () => {
      renderInput({ conversationType: 'channel' });
      send('x'.repeat(154));
      expect(onSend).toHaveBeenCalledTimes(1);
    });
  });

  describe('send failure toasts', () => {
    it('shows the radio no-response toast when the send outcome is unknown', async () => {
      onSend.mockRejectedValueOnce(
        new Error(
          'Send command was issued to the radio, but no response was heard back. The message may or may not have sent successfully.'
        )
      );
      renderInput({ conversationType: 'contact' });

      fireEvent.change(getInput(), { target: { value: 'Hello' } });
      fireEvent.click(getSendButton());

      expect(await screen.findByDisplayValue('Hello')).toBeTruthy();
      expect(mockToast.error).toHaveBeenCalledWith('Radio did not confirm send', {
        description:
          'Send command was issued to the radio, but no response was heard back. The message may or may not have sent successfully.',
      });
    });
  });
});

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { aboutConversation, EmptyChatCard } from '../chat/EmptyChatCard';
import { CONTACT_TYPE_ROOM } from '../../types';
import { PUBLIC_CHANNEL_KEY } from '../../utils/publicChannel';

const KEY = 'AB'.repeat(16);

describe('empty chat summary', () => {
  it('says what the conversation is', () => {
    expect(aboutConversation('channel', PUBLIC_CHANNEL_KEY, null, null)).toMatch(/open channel/);
    expect(aboutConversation('channel', KEY, { is_hashtag: true }, null)).toMatch(/hashtag/);
    expect(aboutConversation('channel', KEY, { is_hashtag: false }, null)).toMatch(/private/);
    expect(
      aboutConversation('contact', 'cd', null, { name: 'Fern Hollow', type: 1, last_seen: null })
    ).toBe('Direct messages with Fern Hollow. Only the two of you can read them.');
    expect(
      aboutConversation('contact', 'cd', null, {
        name: 'Ridge Board',
        type: CONTACT_TYPE_ROOM,
        last_seen: null,
      })
    ).toMatch(/room server/);
  });

  it('shows radio readiness and mute with Unmute', () => {
    const onUnmute = vi.fn();
    const { rerender } = render(
      <EmptyChatCard
        type="channel"
        id={KEY}
        name="#ridge"
        channel={{
          key: KEY,
          name: '#ridge',
          is_hashtag: true,
          on_radio: false,
          last_read_at: null,
          favorite: false,
          muted: true,
        }}
        sendBlockedReason={null}
        onUnmute={onUnmute}
      />
    );
    expect(screen.getByTestId('empty-chat-card')).toHaveTextContent('A radio is ready');
    fireEvent.click(screen.getByRole('button', { name: 'Unmute' }));
    expect(onUnmute).toHaveBeenCalled();

    rerender(
      <EmptyChatCard
        type="channel"
        id={KEY}
        name="#ridge"
        sendBlockedReason="No radio is connected right now."
      />
    );
    expect(screen.getByTestId('empty-chat-card')).toHaveTextContent(
      'No radio is connected right now.'
    );
    expect(screen.queryByRole('button', { name: 'Unmute' })).toBeNull();
  });
});

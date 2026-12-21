import { describe, expect, it } from 'vitest';

import { BRIDGE_NO_ANSWER, friendlyErrorText } from '../apiErrors';

describe('friendlyErrorText', () => {
  it('drops errno codes and raw socket tuples', () => {
    expect(friendlyErrorText("[Errno 111] Connect call failed ('127.0.0.1', 5000)")).toBe(
      'Could not connect'
    );
    expect(friendlyErrorText('[Errno 111] Connection refused')).toBe('The connection was refused');
  });

  it('drops sentences meant for the server log', () => {
    expect(
      friendlyErrorText(
        'Could not reach the radio. Further reconnect failures will be logged only until a connection succeeds.'
      )
    ).toBe('Could not reach the radio.');
    expect(friendlyErrorText('Could not save. See the server log for details.')).toBe(
      'Could not save.'
    );
  });

  it('keeps plain text as it is and capitalizes', () => {
    expect(friendlyErrorText('radio busy')).toBe('Radio busy');
    expect(friendlyErrorText('Channel saved')).toBe('Channel saved');
  });

  it('returns an empty string for nothing useful', () => {
    expect(friendlyErrorText(undefined)).toBe('');
    expect(friendlyErrorText('[Errno 5] ')).toBe('');
  });

  it('the bridge message is plain words', () => {
    expect(BRIDGE_NO_ANSWER).toBe(
      'The radio bridge did not answer. Check that the bridge is running and the radio is on.'
    );
  });
});

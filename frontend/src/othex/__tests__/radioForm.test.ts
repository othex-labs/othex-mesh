import { describe, expect, it } from 'vitest';

import type { RadioConfig } from '../../types';
import { radioUpdateFor, type RadioForm } from '../radio/useRadioForm';

const config = {
  tx_power: 20,
  max_tx_power: 22,
  radio: { freq: 910.525, bw: 62.5, sf: 7, cr: 5 },
  path_hash_mode_supported: false,
} as RadioConfig;

const params = (over: Partial<RadioForm>) =>
  radioUpdateFor(
    'params',
    { freq: '910.525', bw: '62.5', sf: '7', cr: '5', txPower: '20', ...over } as RadioForm,
    config
  );

describe('radio parameters', () => {
  it('takes every whole thousandth', () => {
    for (let k = 902_000; k <= 928_000; k += 7)
      expect(params({ freq: String(k / 1000) }).error).toBeNull();
    expect(params({ freq: '910.527' }).update.radio?.freq).toBe(910.527);
    expect(params({ bw: '7.8' }).error).toBeNull();
  });

  it.each([
    { freq: '915.0006' },
    { freq: '915.0000005' },
    { bw: '0.0009999' },
    { bw: '0.0004' },
    { freq: '0' },
    { bw: '-62.5' },
  ])('says plainly what the radio cannot hold: %o', (over) => {
    expect(params(over).error).toMatch(/at most three decimals/);
    expect(params(over).update).toEqual({});
  });
});

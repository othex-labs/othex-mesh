import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { OthexShellProvider, useOthexShellContext, type OthexShell } from '../nav';

const appShellSource = readFileSync(resolve(__dirname, '../../components/AppShell.tsx'), 'utf8');

function Probe() {
  const shell = useOthexShellContext();
  return <p>{shell ? 'has shell' : 'no shell'}</p>;
}

describe('the Othex shell for core views (1.2.0)', () => {
  it('reaches anything rendered inside the provider', () => {
    render(
      <OthexShellProvider shell={{} as OthexShell}>
        <Probe />
      </OthexShellProvider>
    );
    expect(screen.getByText('has shell')).toBeInTheDocument();
  });

  it('wraps the whole main pane, so packet details in chats and feeds offer Open chat', () => {
    const provider = appShellSource.indexOf('<OthexShellProvider');
    const main = appShellSource.indexOf('<main id="main-content"');
    const mainEnd = appShellSource.indexOf('</main>');
    const providerEnd = appShellSource.indexOf('</OthexShellProvider>');
    expect(provider).toBeGreaterThan(-1);
    expect(provider).toBeLessThan(main);
    expect(providerEnd).toBeGreaterThan(mainEnd);
  });
});

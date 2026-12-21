import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { StatusBar } from '../../components/StatusBar';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '../../components/ui/dialog';
import { Sheet, SheetContent, SheetDescription, SheetTitle } from '../../components/ui/sheet';
import type { HealthStatus } from '../../types';

/**
 * Small text (90%) shrinks rem sizes: h-11 becomes 39.6 px. The close buttons
 * and status bar buttons carry px minimums, and the theme keeps every 11-step
 * size at 44 px or more.
 */

const PX_MIN = ['min-h-[44px]', 'min-w-[44px]'];

const health: HealthStatus = {
  status: 'ok',
  radio_connected: true,
  radio_initializing: false,
  connection_info: null,
  database_size_mb: 1.2,
  oldest_undecrypted_timestamp: null,
  fanout_statuses: {},
  bots_disabled: false,
};

describe('44 px targets at any text size', () => {
  it('the dialog close button keeps a 44 px minimum', () => {
    render(
      <Dialog open>
        <DialogContent>
          <DialogTitle>Example</DialogTitle>
          <DialogDescription>Body</DialogDescription>
        </DialogContent>
      </Dialog>
    );
    expect(screen.getByRole('button', { name: /close/i })).toHaveClass(...PX_MIN);
  });

  it('the sheet close button keeps a 44 px minimum', () => {
    render(
      <Sheet open>
        <SheetContent>
          <SheetTitle>Example</SheetTitle>
          <SheetDescription>Body</SheetDescription>
        </SheetContent>
      </Sheet>
    );
    const sheet = screen.getByRole('dialog');
    expect(within(sheet).getByRole('button', { name: /close/i })).toHaveClass(...PX_MIN);
  });

  it('the status bar icon buttons keep a 44 px minimum', () => {
    render(
      <StatusBar health={health} config={null} onSettingsClick={vi.fn()} onMenuClick={vi.fn()} />
    );
    const icons = screen
      .getAllByRole('button')
      .filter((b) => b.className.split(/\s+/).includes('w-11'));
    expect(icons.length).toBeGreaterThanOrEqual(2);
    for (const b of icons) expect(b).toHaveClass(...PX_MIN);
  });

  it('the theme gives every 11-step size a 44 px floor', () => {
    const css = readFileSync(resolve(__dirname, '../othex-theme.css'), 'utf8').replace(/\s+/g, ' ');
    expect(css).toContain(
      "[data-theme^='othex'] .h-11, [data-theme^='othex'] .min-h-11 { min-height: 44px; }"
    );
    expect(css).toContain(
      "[data-theme^='othex'] .w-11, [data-theme^='othex'] .min-w-11 { min-width: 44px; }"
    );
  });
});

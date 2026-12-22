import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';

import { Sheet, SheetContent, SheetDescription, SheetTitle } from '../components/ui/sheet';

function renderSheet(side: 'bottom' | 'left', className?: string) {
  render(
    <Sheet open>
      <SheetContent side={side} className={className} data-testid="sheet">
        <SheetTitle>Example</SheetTitle>
        <SheetDescription>Example sheet</SheetDescription>
      </SheetContent>
    </Sheet>
  );
  return screen.getByTestId('sheet');
}

describe('SheetContent safe-area padding', () => {
  it('adds the sheet own bottom spacing on top of the safe area', () => {
    const sheet = renderSheet('bottom', '[--sheet-pad-bottom:1rem]');
    // The inline style keeps both parts, so a class can no longer lose the base spacing.
    expect(sheet.style.paddingBottom).toContain('var(--sheet-pad-bottom, 0px)');
    expect(sheet.style.paddingBottom).toContain('var(--safe-area-bottom)');
    expect(sheet.className).toContain('[--sheet-pad-bottom:1rem]');
  });

  it('keeps plain safe-area padding when no spacing is set', () => {
    const sheet = renderSheet('left');
    expect(sheet.style.paddingTop).toContain('var(--safe-area-top)');
    expect(sheet.style.paddingLeft).toContain('var(--safe-area-left)');
  });

  it('titles in medium weight, never bold', () => {
    renderSheet('left');
    const title = screen.getByText('Example');
    expect(title.className).toContain('font-medium');
    expect(title.className).not.toContain('font-semibold');
  });

  it('insets the close button 8px from the edges', () => {
    renderSheet('left');
    const close = screen.getByRole('button', { name: /close/i });
    expect(close.className).toContain('right-2');
    expect(close.className).toContain('top-2');
    expect(close.style.top).toContain('0.5rem');
  });
});

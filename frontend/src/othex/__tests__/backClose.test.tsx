import { act, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { _resetBackLayersForTests, goBackOnePage, pushBackLayer } from '../backClose';
import { Dialog, DialogContent, DialogDescription, DialogTitle } from '../../components/ui/dialog';

function firePop() {
  window.dispatchEvent(new PopStateEvent('popstate', { state: window.history.state }));
}

describe('back closes the open layer', () => {
  beforeEach(() => {
    _resetBackLayersForTests();
    window.history.replaceState(null, '', '/');
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('adds a history entry and closes the layer on back, hiding the pop from the app', () => {
    const close = vi.fn();
    const appListener = vi.fn();
    window.addEventListener('popstate', appListener);
    pushBackLayer(close);
    expect((window.history.state as { othexLayer?: string }).othexLayer).toMatch(/^layer-/);
    // Simulate the browser going back to the entry before ours.
    window.history.replaceState(null, '', '/');
    firePop();
    expect(close).toHaveBeenCalledTimes(1);
    expect(appListener).not.toHaveBeenCalled();
    window.removeEventListener('popstate', appListener);
  });

  it('steps back off its entry when closed another way', () => {
    vi.useFakeTimers();
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => {});
    const release = pushBackLayer(vi.fn());
    release();
    vi.advanceTimersByTime(400);
    expect(back).toHaveBeenCalledTimes(1);
  });

  it('does not step back when the user already moved to another page', () => {
    vi.useFakeTimers();
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => {});
    const release = pushBackLayer(vi.fn());
    release();
    window.history.pushState({ page: 'nodes' }, '', '/#othex/nodes');
    vi.advanceTimersByTime(400);
    expect(back).not.toHaveBeenCalled();
  });

  it('one page back right after a layer closed steps over its entry', () => {
    vi.useFakeTimers();
    const go = vi.spyOn(window.history, 'go').mockImplementation(() => {});
    const back = vi.spyOn(window.history, 'back').mockImplementation(() => {});
    goBackOnePage();
    expect(go).toHaveBeenLastCalledWith(-1);
    const release = pushBackLayer(vi.fn());
    goBackOnePage(); // still open: its own entry, one step closes it
    expect(go).toHaveBeenLastCalledWith(-1);
    release();
    goBackOnePage();
    expect(go).toHaveBeenLastCalledWith(-2);
    window.history.replaceState(null, '', '/'); // the browser arrived there
    vi.advanceTimersByTime(400);
    expect(back).not.toHaveBeenCalled();
  });

  it('a Radix dialog closes on back', () => {
    function Harness() {
      const [open, setOpen] = useState(true);
      return (
        <Dialog open={open} onOpenChange={setOpen}>
          <DialogContent>
            <DialogTitle>Example</DialogTitle>
            <DialogDescription>Body</DialogDescription>
          </DialogContent>
        </Dialog>
      );
    }
    vi.spyOn(window.history, 'back').mockImplementation(() => {});
    render(<Harness />);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    act(() => {
      window.history.replaceState(null, '', '/');
      firePop();
    });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('the dialog close button is a 44px target', () => {
    render(
      <Dialog open>
        <DialogContent>
          <DialogTitle>Example</DialogTitle>
          <DialogDescription>Body</DialogDescription>
        </DialogContent>
      </Dialog>
    );
    const close = screen.getByRole('button', { name: /close/i });
    expect(close.className).toMatch(/h-11/);
    expect(close.className).toMatch(/w-11/);
    fireEvent.keyDown(document.body, { key: 'Escape' });
  });
});

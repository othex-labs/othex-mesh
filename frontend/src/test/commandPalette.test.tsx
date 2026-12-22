import { beforeAll, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, within } from '@testing-library/react';

import { CommandPalette, openCommandPalette } from '../components/CommandPalette';

beforeAll(() => {
  // cmdk scrolls the selected item into view; jsdom has no layout.
  Element.prototype.scrollIntoView ??= vi.fn();
});

function renderPalette() {
  const onSelectConversation = vi.fn();
  render(
    <CommandPalette
      contacts={[]}
      channels={[]}
      onSelectConversation={onSelectConversation}
      onOpenSettings={vi.fn()}
      onRepeaterAutoLogin={vi.fn()}
    />
  );
  act(() => openCommandPalette());
  return { onSelectConversation, dialog: screen.getByRole('dialog') };
}

describe('CommandPalette tools', () => {
  it('uses the same names as the sidebar and keeps the saved view names', () => {
    const { onSelectConversation, dialog } = renderPalette();
    const tools = within(dialog).getByRole('group', { name: 'Tools' });
    expect(
      within(tools)
        .getAllByRole('option')
        .map((o) => o.textContent)
    ).toEqual(['Packets', 'Map', 'Mesh visualizer', 'Message Search', 'Trace']);
    fireEvent.click(within(tools).getByRole('option', { name: 'Map' }));
    expect(onSelectConversation).toHaveBeenCalledWith({ type: 'map', id: 'map', name: 'Node Map' });
  });

  it('still finds a tool by its old name', () => {
    const { dialog } = renderPalette();
    fireEvent.change(within(dialog).getByRole('combobox'), { target: { value: 'route trace' } });
    const tools = within(dialog).getByRole('group', { name: 'Tools' });
    expect(
      within(tools)
        .getAllByRole('option')
        .map((o) => o.textContent)
    ).toContain('Trace');
  });
});

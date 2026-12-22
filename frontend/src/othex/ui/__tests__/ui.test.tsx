import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';

import {
  Banner,
  EmptyState,
  FieldRow,
  ListEditor,
  PageHeader,
  PageSkeleton,
  Section,
  SectionGroup,
  Sparkline,
  sparklinePoints,
  StatTile,
  StatusPill,
  SwitchRow,
} from '..';

describe('PageHeader', () => {
  it('shows title, summary and actions; the title never wraps, the summary takes two lines', () => {
    render(
      <PageHeader
        title="Network"
        summary="12 nodes heard today"
        actions={<button>Refresh</button>}
      />
    );
    const h = screen.getByRole('heading', { name: 'Network' });
    expect(h.className).toContain('whitespace-nowrap');
    expect(h.className).toContain('truncate');
    // The summary wraps to two lines at most instead of being cut short.
    expect(screen.getByText('12 nodes heard today').className).toContain('line-clamp-2');
    expect(screen.getByRole('button', { name: 'Refresh' })).toBeInTheDocument();
    // Keeps its own 16px gutter by default.
    expect(h.closest('header')?.className).toContain('px-4');
  });

  it('flush drops the side padding so the title lines up with the page gutter', () => {
    render(<PageHeader title="Nodes" flush />);
    const header = screen.getByRole('heading', { name: 'Nodes' }).closest('header');
    expect(header?.className).toContain('px-0');
    expect(header?.className).not.toContain('px-4');
  });

  it('wrapTitle lets a long name take two lines and keeps the full name', () => {
    const name = 'Hilltop Repeater North Ridge Relay Station';
    render(<PageHeader title={name} wrapTitle />);
    const h = screen.getByRole('heading', { name });
    expect(h.className).toContain('line-clamp-2');
    expect(h.className).toContain('break-words');
    expect(h.className).not.toContain('whitespace-nowrap');
    expect(h).toHaveAttribute('title', name);
  });
});

describe('Sparkline', () => {
  it('builds points across the width and handles flat or empty data', () => {
    expect(sparklinePoints([], 80, 24)).toBe('');
    expect(sparklinePoints([5], 80, 24)).toBe('0,12.0 80,12.0');
    expect(sparklinePoints([3, 3, 3], 80, 24)).toBe('0.0,12.0 40.0,12.0 80.0,12.0');
    const pts = sparklinePoints([0, 10], 80, 24).split(' ');
    expect(pts[0]).toBe('0.0,22.5'); // lowest value at the bottom
    expect(pts[1]).toBe('80.0,1.5'); // highest at the top
    expect(sparklinePoints([1, Number.NaN, 2], 10, 10).split(' ')).toHaveLength(2);
  });

  it('renders an accessible SVG when labelled', () => {
    render(<Sparkline values={[1, 2, 3]} label="Packets per minute" />);
    const svg = screen.getByRole('img', { name: 'Packets per minute' });
    expect(svg.querySelector('polyline')).not.toBeNull();
  });
});

describe('StatTile and StatusPill', () => {
  it('shows label, value, hint, tone dot and sparkline slot', () => {
    const { container } = render(
      <StatTile
        label="Packets"
        value="1,204"
        hint="last 24 h"
        tone="ok"
        sparkline={<span data-testid="spark" />}
      />
    );
    expect(screen.getByText('Packets')).toBeInTheDocument();
    expect(screen.getByText('1,204')).toBeInTheDocument();
    expect(screen.getByText('last 24 h')).toBeInTheDocument();
    expect(screen.getByTestId('spark')).toBeInTheDocument();
    expect(container.querySelector('[data-tone="ok"]')).not.toBeNull();
  });

  it('never truncates the value; hints wrap to two lines', () => {
    render(
      <StatTile
        label="Signal"
        value="12.5 dB"
        hint="10 readings · 7d"
        sparkline={<Sparkline values={[1, 2, 3]} />}
      />
    );
    const value = screen.getByTestId('othex-stat-value');
    expect(value).toHaveTextContent('12.5 dB');
    expect(value.className).not.toMatch(/truncate/);
    expect(value.className).toMatch(/whitespace-nowrap/);
    const hint = screen.getByTestId('othex-stat-hint');
    expect(hint.className).toMatch(/line-clamp-2/);
    expect(hint).toHaveAttribute('title', '10 readings · 7d');
    // The sparkline sits in a shrinking slot that wraps under the value.
    expect(screen.getByTestId('othex-stat-spark').className).toMatch(/min-w-10/);
    expect(screen.getByTestId('othex-stat-spark').parentElement?.className).toMatch(/flex-wrap/);
  });

  it('becomes one button when it opens something', () => {
    const open = vi.fn();
    const { container } = render(
      <StatTile label="Nodes known" value="42" hint="7 heard in 24h" onClick={open} />
    );
    const tile = screen.getByRole('button', { name: /Nodes known\s*42/ });
    expect(tile).toHaveAttribute('type', 'button');
    expect(container.querySelector('button div')).toBeNull();
    fireEvent.click(tile);
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('pill carries its tone', () => {
    render(<StatusPill tone="warn">Weak signal</StatusPill>);
    expect(screen.getByText('Weak signal').closest('[data-tone]')).toHaveAttribute(
      'data-tone',
      'warn'
    );
  });
});

describe('Section and SectionGroup', () => {
  it('shows the summary only while closed and toggles', () => {
    render(
      <Section title="Sounds" summary="Chime on">
        <p>Body</p>
      </Section>
    );
    const header = screen.getByRole('button', { name: /Sounds/ });
    expect(header).toHaveAttribute('aria-expanded', 'false');
    // A long summary wraps to two lines instead of being cut, with the chevron level with the title.
    expect(screen.getByText('Chime on')).toHaveClass('line-clamp-2');
    expect(header).toHaveClass('items-start');
    expect(header.querySelector('svg')).toHaveClass('mt-0.5');
    expect(screen.queryByText('Body')).toBeNull();
    fireEvent.click(header);
    expect(header).toHaveAttribute('aria-expanded', 'true');
    expect(header).toHaveClass('items-center');
    expect(screen.getByText('Body')).toBeInTheDocument();
    expect(screen.queryByText('Chime on')).toBeNull();
  });

  it('opens one at a time inside a group, honoring defaultOpen', () => {
    render(
      <SectionGroup>
        <Section id="a" title="Alpha">
          A body
        </Section>
        <Section id="b" title="Bravo" defaultOpen>
          B body
        </Section>
        <Section id="c" title="Charlie" defaultOpen>
          C body
        </Section>
      </SectionGroup>
    );
    // Only the first defaultOpen section opens.
    expect(screen.getByText('B body')).toBeInTheDocument();
    expect(screen.queryByText('C body')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Alpha/ }));
    expect(screen.getByText('A body')).toBeInTheDocument();
    expect(screen.queryByText('B body')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Alpha/ }));
    expect(screen.queryByText('A body')).toBeNull();
  });

  it('supports a controlled group', () => {
    const onOpenChange = vi.fn();
    render(
      <SectionGroup openId="b" onOpenChange={onOpenChange}>
        <Section id="a" title="Alpha">
          A body
        </Section>
        <Section id="b" title="Bravo">
          B body
        </Section>
      </SectionGroup>
    );
    expect(screen.getByText('B body')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Alpha/ }));
    expect(onOpenChange).toHaveBeenCalledWith('a');
  });
});

describe('SwitchRow and FieldRow', () => {
  function Harness({ disabled }: { disabled?: boolean }) {
    const [on, setOn] = useState(false);
    return (
      <SwitchRow
        name="Message sound"
        hint="A soft chime for new messages"
        checked={on}
        onCheckedChange={setOn}
        disabled={disabled}
      />
    );
  }

  it('toggles from the switch and from the row, with the hint as description', () => {
    render(<Harness />);
    const sw = screen.getByRole('switch', { name: 'Message sound' });
    expect(sw).toHaveAccessibleDescription('A soft chime for new messages');
    expect(sw).toHaveAttribute('aria-checked', 'false');
    fireEvent.click(sw);
    expect(sw).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(screen.getByText('A soft chime for new messages'));
    expect(sw).toHaveAttribute('aria-checked', 'false');
  });

  it('does not toggle when disabled', () => {
    render(<Harness disabled />);
    fireEvent.click(screen.getByText('Message sound'));
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false');
  });

  it('labels its control and shows hint and error', () => {
    render(
      <FieldRow label="Name" hint="Shown to others" htmlFor="n" error="Too long">
        <input id="n" />
      </FieldRow>
    );
    expect(screen.getByLabelText('Name')).toBeInTheDocument();
    expect(screen.getByText('Shown to others')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Too long');
  });
});

describe('ListEditor', () => {
  function Harness({ validate }: { validate?: (v: string) => string | null }) {
    const [items, setItems] = useState<string[]>(['alpha']);
    return <ListEditor items={items} onChange={setItems} label="Keyword" validate={validate} />;
  }

  it('adds with Enter and the button, removes, and refuses duplicates', () => {
    render(<Harness />);
    const input = screen.getByRole('textbox', { name: 'Keyword' });
    fireEvent.change(input, { target: { value: ' bravo ' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(screen.getByText('bravo')).toBeInTheDocument();
    expect(input).toHaveValue('');

    fireEvent.change(input, { target: { value: 'charlie' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(screen.getByText('charlie')).toBeInTheDocument();

    fireEvent.change(input, { target: { value: 'alpha' } });
    fireEvent.click(screen.getByRole('button', { name: 'Add' }));
    expect(screen.getByRole('alert')).toHaveTextContent('already in the list');

    fireEvent.click(screen.getByRole('button', { name: 'Remove bravo' }));
    expect(screen.queryByText('bravo')).toBeNull();
  });

  it('shows a validation problem in plain words', () => {
    render(<Harness validate={(v) => (v.length > 3 ? 'Keep it short.' : null)} />);
    const input = screen.getByRole('textbox', { name: 'Keyword' });
    fireEvent.change(input, { target: { value: 'toolong' } });
    fireEvent.keyDown(input, { key: 'Enter' });
    expect(screen.getByRole('alert')).toHaveTextContent('Keep it short.');
    expect(screen.queryByText('toolong')).toBeNull();
  });
});

describe('EmptyState, PageSkeleton and Banner', () => {
  it('empty state shows its line and action', () => {
    render(
      <EmptyState icon={<span>*</span>} text="No nodes yet." action={<button>Scan</button>} />
    );
    expect(screen.getByText('No nodes yet.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Scan' })).toBeInTheDocument();
  });

  it('skeleton is a busy status with pulse rows', () => {
    const { container } = render(<PageSkeleton rows={3} label="Loading nodes" />);
    const status = screen.getByRole('status');
    expect(status).toHaveAttribute('aria-busy', 'true');
    expect(status).toHaveTextContent('Loading nodes');
    expect(container.querySelectorAll('[data-skeleton-row]')).toHaveLength(3);
    expect(container.innerHTML).toContain('animate-pulse');
  });

  it('banner shows text, tone and action', () => {
    const onClick = vi.fn();
    render(
      <Banner tone="warn" action={{ label: 'Retry', onClick }}>
        Server not reachable.
      </Banner>
    );
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Server not reachable.');
    expect(alert).toHaveAttribute('data-tone', 'warn');
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(onClick).toHaveBeenCalled();
  });

  it('info banner is a polite status', () => {
    render(<Banner>Saved.</Banner>);
    expect(screen.getByRole('status')).toHaveTextContent('Saved.');
  });
});

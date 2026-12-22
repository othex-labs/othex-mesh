import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen, waitFor } from '@testing-library/react';

import { resetMeshHeardForTests } from '../chat/meshHeard';
import { resetAnalyzerLookupsForTests } from '../networkApi';
import CreditsPage from '../pages/CreditsPage';

function lookups(enabled: boolean) {
  const fetchMock = vi.fn(async () => new Response(JSON.stringify({ enabled })));
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
  resetAnalyzerLookupsForTests();
  resetMeshHeardForTests();
});

describe('CreditsPage', () => {
  it('lists every project with its source and license', async () => {
    lookups(true);
    const { container } = render(<CreditsPage />);
    const sources = [
      'jkingsman/Remote-Terminal-for-MeshCore',
      'meshcore-dev/MeshCore',
      'zjs81/meshcore-open',
      'agessaman/meshcore-bot',
      'HamRadioDude/MESHTop',
      'fdlamotte/meshcore_py',
    ];
    for (const source of sources) {
      expect(container).toHaveTextContent(source);
      expect(container.querySelector(`a[href="https://github.com/${source}"]`)).not.toBeNull();
    }
    expect(container).toHaveTextContent('SIL Open Font License (OFL)');
    expect(container).toHaveTextContent('RemoteTerm for MeshCore');
    expect(container).toHaveTextContent('By Jack Kingsman.');
    expect(screen.getAllByText(/License: MIT/)).toHaveLength(6);
    expect(await screen.findByRole('link', { name: 'Florida mesh analyzer' })).toHaveAttribute(
      'href',
      'https://analyzer.mc.flmesh.us'
    );
  });

  it('credits the analyzer without a link while lookups are off (1.2.0)', async () => {
    const fetchMock = lookups(false);
    render(<CreditsPage />);
    expect(screen.getByText('Florida mesh analyzer')).toBeInTheDocument();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByRole('link', { name: /mesh analyzer/ })).not.toBeInTheDocument();
    expect(screen.getByText(/only while analyzer lookups are on/)).toBeInTheDocument();
  });

  it('opens links safely and never uses bold', async () => {
    lookups(true);
    const { container } = render(<CreditsPage />);
    await screen.findByRole('link', { name: 'Florida mesh analyzer' });
    for (const link of container.querySelectorAll('a')) {
      expect(link).toHaveAttribute('target', '_blank');
      expect(link.getAttribute('rel')).toContain('noopener');
    }
    expect(container.innerHTML).not.toMatch(/font-(semibold|bold|extrabold|black)/);
  });
});

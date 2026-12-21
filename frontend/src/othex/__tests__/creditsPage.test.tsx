import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';

import CreditsPage from '../pages/CreditsPage';

describe('CreditsPage', () => {
  it('lists every project with its source and license', () => {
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
    expect(screen.getByRole('link', { name: 'Florida mesh analyzer' })).toHaveAttribute(
      'href',
      'https://analyzer.mc.flmesh.us'
    );
  });

  it('opens links safely and never uses bold', () => {
    const { container } = render(<CreditsPage />);
    for (const link of container.querySelectorAll('a')) {
      expect(link).toHaveAttribute('target', '_blank');
      expect(link.getAttribute('rel')).toContain('noopener');
    }
    expect(container.innerHTML).not.toMatch(/font-(semibold|bold|extrabold|black)/);
  });
});

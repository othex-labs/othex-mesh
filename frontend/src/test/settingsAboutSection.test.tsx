import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { version } from '../../package.json';
import { SettingsAboutSection } from '../components/settings/SettingsAboutSection';

describe('SettingsAboutSection', () => {
  it('renders the debug support snapshot link', () => {
    render(
      <SettingsAboutSection
        health={{
          status: 'ok',
          radio_connected: true,
          radio_initializing: false,
          connection_info: 'Serial: /dev/ttyUSB0',
          app_info: {
            version: '3.2.0-test',
            commit_hash: 'deadbeef',
          },
          database_size_mb: 1.2,
          oldest_undecrypted_timestamp: null,
          fanout_statuses: {},
          bots_disabled: false,
        }}
      />
    );

    const link = screen.getByRole('link', { name: /Open debug support snapshot/i });
    expect(link).toHaveAttribute('href', './api/debug');
    expect(link).toHaveAttribute('target', '_blank');
  });

  it('leads with Othex Mesh and points to the Credits page', () => {
    render(
      <SettingsAboutSection
        health={{
          status: 'ok',
          radio_connected: true,
          radio_initializing: false,
          connection_info: 'Serial: /dev/ttyUSB0',
          app_info: { version, commit_hash: 'abc1234' },
          database_size_mb: 1.2,
          oldest_undecrypted_timestamp: null,
          fanout_statuses: {},
          bots_disabled: false,
        }}
      />
    );
    expect(screen.getByRole('heading', { name: `Othex Mesh ${version}` })).toBeInTheDocument();
    expect(screen.getByText('abc1234')).toBeInTheDocument();
    expect(
      screen.getByText('Many open-source projects, brought together into one tool.')
    ).toBeInTheDocument();
    expect(screen.getByText('Brought to the mesh community by ⚡️Zany')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Credits' })).toHaveAttribute('href', '#othex/credits');
    expect(screen.getByRole('link', { name: 'Othex Corp' })).toHaveAttribute(
      'href',
      'https://othexcorp.com'
    );
    expect(screen.queryByRole('link', { name: /Report a Bug/i })).toBeNull();
    expect(screen.queryByRole('link', { name: /Changelog/i })).toBeNull();
    expect(screen.queryByRole('link', { name: /coffee/i })).toBeNull();
  });
});

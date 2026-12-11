import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import Configuration from './Configuration';
import { createAppAbility } from '../contexts/Can';

const ability = createAppAbility();

vi.mock('react-i18next', () => {
  return {
    useTranslation: () => ({
      t: (value: string) => value,
    }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

vi.mock('../hooks/PermissionService', () => {
  return {
    usePermissionFetcher: () => ({ ability, permissionsLoaded: true }),
  };
});

vi.mock('./ProcessModelScheduleList', () => {
  return { default: () => <div>schedule list</div> };
});
vi.mock('./AuthenticationList', () => {
  return { default: () => <div>authentication list</div> };
});
vi.mock('./Extension', () => {
  return { default: () => <div>extension page</div> };
});

const renderAt = (path: string, extensionUxElements: any[] = []) =>
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route
          path="/configuration/*"
          element={<Configuration extensionUxElements={extensionUxElements} />}
        />
      </Routes>
    </MemoryRouter>,
  );

const selectedTabs = () =>
  screen
    .getAllByRole('tab')
    .filter((tab) => tab.getAttribute('aria-selected') === 'true')
    .map((tab) => tab.textContent);

describe('Configuration', () => {
  it('selects the Schedules tab for a user who can see only that tab', () => {
    // Support users can read schedules but not secrets or authentications.
    ability.update([
      { action: 'GET', subject: '/v1.0/process-model-schedules' },
    ]);

    renderAt('/configuration/schedules');

    const tabs = screen.getAllByRole('tab');
    expect(tabs.map((tab) => tab.textContent)).toEqual(['schedules']);
    expect(tabs[0]).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('schedule list')).toBeInTheDocument();
  });

  it('selects the tab for the page when the user can see every tab', () => {
    ability.update([
      { action: 'GET', subject: 'all' },
      { action: 'manage', subject: 'all' },
    ]);

    renderAt('/configuration/authentications', [
      {
        label: 'Reports',
        page: '/reports',
        display_location: 'configuration_tab_item',
      },
    ]);
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      'secrets',
      'authentications',
      'schedules',
      'Reports',
    ]);
    expect(selectedTabs()).toEqual(['authentications']);
  });

  it('opens the first tab the user can see', async () => {
    ability.update([
      { action: 'GET', subject: '/v1.0/process-model-schedules' },
    ]);

    renderAt('/configuration');

    expect(await screen.findByText('schedule list')).toBeInTheDocument();
    expect(selectedTabs()).toEqual(['schedules']);
  });

  it('selects the Secrets tab on a secret page', () => {
    ability.update([{ action: 'manage', subject: 'all' }]);

    renderAt('/configuration/secrets/new');

    expect(selectedTabs()).toEqual(['secrets']);
  });

  it('selects an extension tab on its page', () => {
    ability.update([{ action: 'manage', subject: 'all' }]);

    renderAt('/configuration/extension/reports', [
      {
        label: 'Reports',
        page: '/reports',
        display_location: 'configuration_tab_item',
      },
    ]);

    expect(selectedTabs()).toEqual(['Reports']);
  });
});

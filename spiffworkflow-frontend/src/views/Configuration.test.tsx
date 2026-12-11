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

const reportsTab = [
  {
    label: 'Reports',
    page: '/reports',
    display_location: 'configuration_tab_item',
  },
];

describe('Configuration', () => {
  it('opens the only tab a user who can read schedules can see', async () => {
    // Support users can read schedules but not secrets or authentications.
    ability.update([
      { action: 'GET', subject: '/v1.0/process-model-schedules' },
    ]);

    renderAt('/configuration');

    expect(await screen.findByText('schedule list')).toBeInTheDocument();
    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      'schedules',
    ]);
    expect(selectedTabs()).toEqual(['schedules']);
  });

  it.each([
    ['/configuration/authentications', 'authentications'],
    ['/configuration/secrets/new', 'secrets'],
    ['/configuration/extension/reports', 'Reports'],
  ])('on %s, selects the %s tab', (path, tab) => {
    ability.update([{ action: 'manage', subject: 'all' }]);

    renderAt(path, reportsTab);

    expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual([
      'secrets',
      'authentications',
      'schedules',
      'Reports',
    ]);
    expect(selectedTabs()).toEqual([tab]);
  });
});

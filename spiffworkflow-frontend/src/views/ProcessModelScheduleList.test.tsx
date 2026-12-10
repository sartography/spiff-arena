import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import ProcessModelScheduleList from './ProcessModelScheduleList';

vi.mock('react-i18next', () => {
  return {
    useTranslation: () => ({
      t: (value: string) => value,
    }),
    initReactI18next: { type: '3rdParty', init: () => {} },
  };
});

const respondWith = (status: number, body: string) => {
  vi.stubGlobal(
    'fetch',
    vi.fn(() =>
      Promise.resolve(
        new Response(body, {
          status,
          headers: { 'Content-Type': 'application/json' },
        }),
      ),
    ),
  );
};

const renderList = () =>
  render(
    <MemoryRouter>
      <ProcessModelScheduleList />
    </MemoryRouter>,
  );

describe('ProcessModelScheduleList', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('lists the schedules', async () => {
    respondWith(
      200,
      JSON.stringify({
        results: [
          {
            process_model_identifier: 'site-administration/reaper',
            process_model_display_name: 'Reaper',
            bpmn_timer_expression: '"R/2026-11-09T00:00:00Z/P1D"',
            max_runs: null,
            interval_in_seconds: 86400,
            next_run_at_in_seconds: 1796947200,
            last_process_instance: {
              id: 7,
              status: 'complete',
              start_in_seconds: 1796860800,
            },
          },
        ],
      }),
    );

    renderList();

    expect(await screen.findByText('Reaper')).toBeInTheDocument();
    expect(
      screen.getByText('"R/2026-11-09T00:00:00Z/P1D"'),
    ).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '7' })).toHaveAttribute(
      'href',
      '/process-instances/site-administration:reaper/7',
    );
  });

  it('says so when the backend does not have the schedule list', async () => {
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    respondWith(
      404,
      JSON.stringify({ status: 404, title: 'Not Found', detail: 'Not Found' }),
    );

    renderList();

    expect(
      await screen.findByText('schedules_not_supported'),
    ).toBeInTheDocument();
    expect(alert).not.toHaveBeenCalled();
  });

  it('shows a warning when the response is not JSON', async () => {
    const alert = vi.spyOn(window, 'alert').mockImplementation(() => {});
    vi.spyOn(console, 'error').mockImplementation(() => {});
    respondWith(502, '<html>Bad Gateway</html>');

    renderList();

    expect(
      await screen.findByText('schedules_failed_to_load'),
    ).toBeInTheDocument();
    expect(alert).not.toHaveBeenCalled();
  });
});

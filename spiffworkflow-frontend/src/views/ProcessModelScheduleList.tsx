import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  Alert,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from '@mui/material';
import HttpService from '../services/HttpService';
import FormattedDateTime from '../components/FormattedDateTime';
import { processInstanceShowPagePath } from '../hooks/useProcessInstanceShowPageUrl';
import { modifyProcessIdentifierForPathParam } from '../helpers';
import { ProcessModelSchedule } from '../interfaces';

// 'unavailable': the backend is older than this page and has no schedule list.
type LoadState = 'loading' | 'loaded' | 'unavailable' | 'failed';

export default function ProcessModelScheduleList() {
  const { t } = useTranslation();
  const [schedules, setSchedules] = useState<ProcessModelSchedule[]>([]);
  const [loadState, setLoadState] = useState<LoadState>('loading');

  useEffect(() => {
    HttpService.makeCallToBackend({
      path: '/process-model-schedules',
      successCallback: (result: any) => {
        setSchedules(Array.isArray(result?.results) ? result.results : []);
        setLoadState('loaded');
      },
      // An older backend answers 404 (or something that is not JSON). Either
      // way, say so on the page instead of raising an alert.
      failureCallback: (error: any) => {
        const notFound =
          error?.status_code === 404 ||
          error?.error_code === 'not_found' ||
          error?.status === 404;
        setLoadState(notFound ? 'unavailable' : 'failed');
      },
      onUnauthorized: () => setLoadState('failed'),
    });
  }, []);

  if (loadState === 'loading') {
    return null;
  }
  if (loadState === 'unavailable') {
    return <Alert severity="info">{t('schedules_not_supported')}</Alert>;
  }
  if (loadState === 'failed') {
    return <Alert severity="warning">{t('schedules_failed_to_load')}</Alert>;
  }
  if (schedules.length === 0) {
    return <Typography>{t('no_schedules')}</Typography>;
  }

  return (
    <>
      <Typography sx={{ mb: 2 }}>{t('schedules_description')}</Typography>
      <TableContainer component={Paper}>
        <Table size="small" data-testid="process-model-schedule-table">
          <TableHead>
            <TableRow>
              <TableCell>{t('process_model')}</TableCell>
              <TableCell>{t('schedule_timer')}</TableCell>
              <TableCell>{t('schedule_next_run')}</TableCell>
              <TableCell>{t('schedule_last_instance')}</TableCell>
            </TableRow>
          </TableHead>
          <TableBody>
            {schedules.map((schedule) => {
              const modifiedIdentifier = modifyProcessIdentifierForPathParam(
                schedule.process_model_identifier,
              );
              const lastInstance = schedule.last_process_instance;
              return (
                <TableRow key={schedule.process_model_identifier}>
                  <TableCell>
                    <Link to={`/process-models/${modifiedIdentifier}`}>
                      {schedule.process_model_display_name ||
                        schedule.process_model_identifier}
                    </Link>
                  </TableCell>
                  <TableCell>
                    <code>{schedule.bpmn_timer_expression}</code>
                  </TableCell>
                  <TableCell>
                    <FormattedDateTime
                      seconds={schedule.next_run_at_in_seconds}
                      placeholder=""
                    />
                  </TableCell>
                  <TableCell>
                    {lastInstance && lastInstance.id !== null ? (
                      <>
                        <Link
                          to={processInstanceShowPagePath(
                            'all',
                            schedule.process_model_identifier,
                            lastInstance.id,
                          )}
                        >
                          {lastInstance.id}
                        </Link>{' '}
                        ({lastInstance.status})
                      </>
                    ) : null}
                    {lastInstance && lastInstance.id === null
                      ? lastInstance.status
                      : null}
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </Table>
      </TableContainer>
    </>
  );
}

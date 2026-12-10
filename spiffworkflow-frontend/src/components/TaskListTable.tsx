import { ReactElement, useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Button,
  Table,
  TableHead,
  TableBody,
  TableRow,
  TableCell,
  Modal,
  Stack,
  Box,
} from '@mui/material';
import { Link, useSearchParams } from 'react-router-dom';
import { TimeAgo } from '../helpers/timeago';
import UserService from '../services/UserService';
import PaginationForTable from './PaginationForTable';
import {
  formDataForTask,
  getPageInfoFromSearchParams,
  modifyProcessIdentifierForPathParam,
  refreshAtInterval,
} from '../helpers';
import HttpService from '../services/HttpService';
import { PaginationObject, ProcessInstanceTask, Task } from '../interfaces';
import CustomForm from './CustomForm';
import InstructionsForEndUser from './InstructionsForEndUser';
import DateAndTimeService from '../services/DateAndTimeService';
import FormattedDateTime from './FormattedDateTime';
import {
  processInstanceShowPagePath,
  useProcessInstancePageAccess,
} from '../hooks/useProcessInstanceShowPageUrl';

type OwnProps = {
  apiPath: string;

  additionalParams?: string;
  autoReload?: boolean;
  canCompleteAllTasks?: boolean;
  defaultPerPage?: number;
  hideIfNoTasks?: boolean;
  paginationClassName?: string;
  paginationQueryParamPrefix?: string;
  // Change it to load the tasks again. The shown tasks stay until the new ones arrive.
  refreshKey?: number;
  shouldPaginateTable?: boolean;
  showActionsColumn?: boolean;
  showCompletedBy?: boolean;
  showDateStarted?: boolean;
  showLastUpdated?: boolean;
  showProcessId?: boolean;
  showProcessModelIdentifier?: boolean;
  showStartedBy?: boolean;
  showTableDescriptionAsTooltip?: boolean;
  showViewFormDataButton?: boolean;
  showWaitingOn?: boolean;
  tableDescription?: string;
  tableTitle?: string;
  textToShowIfEmpty?: string;
};

export default function TaskListTable({
  apiPath,

  additionalParams,
  autoReload = false,
  canCompleteAllTasks = false,
  defaultPerPage = 5,
  hideIfNoTasks = false,
  paginationClassName,
  paginationQueryParamPrefix,
  refreshKey,
  shouldPaginateTable = true,
  showActionsColumn = true,
  showCompletedBy = false,
  showDateStarted = true,
  showLastUpdated = true,
  showProcessId = true,
  showProcessModelIdentifier = true,
  showStartedBy = true,
  showTableDescriptionAsTooltip = false,
  showViewFormDataButton = false,
  showWaitingOn = true,
  tableDescription,
  tableTitle,
  textToShowIfEmpty,
}: OwnProps) {
  const [searchParams] = useSearchParams();
  const { t } = useTranslation();
  const [tasks, setTasks] = useState<ProcessInstanceTask[] | null>(null);
  const [pagination, setPagination] = useState<PaginationObject | null>(null);
  const [formSubmissionTask, setFormSubmissionTask] = useState<Task | null>(
    null,
  );

  const instancePageUrl = (task: ProcessInstanceTask) =>
    processInstanceShowPagePath(
      'for-me',
      task.process_model_identifier,
      task.process_instance_id,
    );
  const { canReadPage } = useProcessInstancePageAccess(
    showProcessId ? (tasks ?? []).map(instancePageUrl) : [],
  );

  const preferredUsername = UserService.getPreferredUsername();
  const userEmail = UserService.getUserEmail();

  useEffect(() => {
    // A refresh or new params replace this effect; ignore its late responses.
    let isCurrent = true;
    const getTasks = () => {
      const { page, perPage } = getPageInfoFromSearchParams(
        searchParams,
        defaultPerPage,
        undefined,
        paginationQueryParamPrefix,
      );
      const setTasksFromResult = (result: any) => {
        if (!isCurrent) {
          return;
        }
        setTasks(result.results);
        setPagination(result.pagination);
      };
      let params = `?per_page=${perPage}&page=${page}`;
      if (additionalParams) {
        params += `&${additionalParams}`;
      }
      HttpService.makeCallToBackend({
        path: `${apiPath}${params}`,
        successCallback: setTasksFromResult,
      });
    };
    getTasks();
    let stopAutoReload: (() => void) | undefined;
    if (autoReload) {
      stopAutoReload = refreshAtInterval(
        DateAndTimeService.REFRESH_INTERVAL_SECONDS,
        DateAndTimeService.REFRESH_TIMEOUT_SECONDS,
        getTasks,
      );
    }
    return () => {
      isCurrent = false;
      stopAutoReload?.();
    };
  }, [
    additionalParams,
    apiPath,
    autoReload,
    defaultPerPage,
    paginationQueryParamPrefix,
    refreshKey,
    searchParams,
  ]);

  const getWaitingForTableCellComponent = (
    processInstanceTask: ProcessInstanceTask,
  ) => {
    let fullUsernameString = '';
    let shortUsernameString = '';
    if (processInstanceTask.potential_owner_usernames) {
      fullUsernameString = processInstanceTask.potential_owner_usernames;
      const usernames =
        processInstanceTask.potential_owner_usernames.split(',');
      const firstTwoUsernames = usernames.slice(0, 2);
      if (usernames.length > 2) {
        firstTwoUsernames.push('...');
      }
      shortUsernameString = firstTwoUsernames.join(',');
    }
    if (processInstanceTask.assigned_user_group_identifier) {
      fullUsernameString = processInstanceTask.assigned_user_group_identifier;
      shortUsernameString = processInstanceTask.assigned_user_group_identifier;
    }
    return <span title={fullUsernameString}>{shortUsernameString}</span>;
  };

  const formSubmissionModal = () => {
    if (formSubmissionTask) {
      // TODO: move this and the code from TaskShow to new component to handle instructions and manual tasks
      let formUiSchema;
      let jsonSchema = formSubmissionTask.form_schema;
      if (formSubmissionTask.typename !== 'UserTask') {
        jsonSchema = {
          type: 'object',
          required: [],
          properties: {
            isManualTask: {
              type: 'boolean',
              title: 'Is ManualTask',
              default: true,
            },
          },
        };
        formUiSchema = {
          isManualTask: {
            'ui:widget': 'hidden',
          },
        };
      } else if (formSubmissionTask.form_ui_schema) {
        formUiSchema = formSubmissionTask.form_ui_schema;
      }
      return (
        <Modal
          open={!!formSubmissionTask}
          onClose={() => setFormSubmissionTask(null)}
          aria-labelledby="modal-title"
          aria-describedby="modal-description"
          sx={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          <Box
            sx={{
              width: '80%',
              maxWidth: 800,
              maxHeight: '90vh',
              overflowY: 'auto',
              bgcolor: 'background.paper',
              border: '2px solid',
              borderColor: 'divider',
              boxShadow: 24,
              p: 4,
              borderRadius: 2,
            }}
          >
            <h2 id="modal-title">{formSubmissionTask.name_for_display}</h2>
            <div className="indented-content explanatory-message">
              ✅ You completed this task{' '}
              {TimeAgo.inWords(formSubmissionTask.end_in_seconds)}
              <div>
                <Stack direction="row" spacing={2}>
                  {t('guid')}: {formSubmissionTask.guid}
                </Stack>
              </div>
            </div>
            <hr />
            <div className="with-bottom-margin">
              <InstructionsForEndUser task={formSubmissionTask} allowCollapse />
            </div>
            <CustomForm
              id={formSubmissionTask.guid}
              key={formSubmissionTask.guid}
              formData={formDataForTask(formSubmissionTask)}
              fileDownloadContext={formSubmissionTask}
              schema={jsonSchema}
              uiSchema={formUiSchema}
              disabled
            >
              {/* this hides the submit button */}
              {true}
            </CustomForm>
          </Box>
        </Modal>
      );
    }
    return null;
  };

  const getFormSubmissionDataForTask = (
    processInstanceTask: ProcessInstanceTask,
  ) => {
    HttpService.makeCallToBackend({
      path: `/tasks/${processInstanceTask.process_instance_id}/${processInstanceTask.task_id}?with_form_data=true`,
      httpMethod: 'GET',
      successCallback: (result: Task) => setFormSubmissionTask(result),
    });
  };

  const processIdRowElement = (processInstanceTask: ProcessInstanceTask) => {
    const url = instancePageUrl(processInstanceTask);
    return (
      <TableCell>
        {canReadPage(url) ? (
          <Link
            data-testid="process-instance-show-link-id"
            to={url}
            title={`View process instance ${processInstanceTask.process_instance_id}`}
          >
            {processInstanceTask.process_instance_id}
          </Link>
        ) : (
          processInstanceTask.process_instance_id
        )}
      </TableCell>
    );
  };

  const dealWithProcessCells = (
    rowElements: ReactElement[],
    processInstanceTask: ProcessInstanceTask,
  ) => {
    if (showProcessId) {
      rowElements.push(processIdRowElement(processInstanceTask));
    }
    if (showProcessModelIdentifier) {
      const modifiedProcessModelIdentifier =
        modifyProcessIdentifierForPathParam(
          processInstanceTask.process_model_identifier,
        );
      rowElements.push(
        <TableCell>
          <Link
            data-testid="process-model-show-link"
            to={`/process-models/${modifiedProcessModelIdentifier}`}
            title={processInstanceTask.process_model_identifier}
          >
            {processInstanceTask.process_model_display_name}
          </Link>
        </TableCell>,
      );
    }
  };

  const getActionButtons = (processInstanceTask: ProcessInstanceTask) => {
    const taskUrl = `/tasks/${processInstanceTask.process_instance_id}/${processInstanceTask.task_id}`;
    const regex = new RegExp(`\\b(${preferredUsername}|${userEmail})\\b`);
    let hasAccessToCompleteTask = false;
    if (
      canCompleteAllTasks ||
      (processInstanceTask.potential_owner_usernames || '').match(regex)
    ) {
      hasAccessToCompleteTask = true;
    }

    const actions = [];
    if (
      !(
        processInstanceTask.process_instance_status in
        ['suspended', 'completed', 'error']
      ) &&
      !processInstanceTask.completed
    ) {
      actions.push(
        <Button
          component={Link}
          variant="contained"
          to={taskUrl}
          disabled={!hasAccessToCompleteTask}
          size="small"
        >
          {t('go')}
        </Button>,
      );
    }
    if (showViewFormDataButton) {
      actions.push(
        <Button
          variant="contained"
          onClick={() => getFormSubmissionDataForTask(processInstanceTask)}
        >
          {t('view_task')}
        </Button>,
      );
    }
    return actions;
  };

  const getTableRow = (processInstanceTask: ProcessInstanceTask) => {
    const rowElements: ReactElement[] = [];

    dealWithProcessCells(rowElements, processInstanceTask);

    rowElements.push(
      <TableCell
        title={`task id: ${processInstanceTask.name}, spiffworkflow task guid: ${processInstanceTask.id}`}
      >
        {processInstanceTask.task_title
          ? processInstanceTask.task_title
          : processInstanceTask.task_name}
      </TableCell>,
    );
    if (showStartedBy) {
      rowElements.push(
        <TableCell>{processInstanceTask.process_initiator_username}</TableCell>,
      );
    }
    if (showWaitingOn) {
      rowElements.push(
        <TableCell>
          {getWaitingForTableCellComponent(processInstanceTask)}
        </TableCell>,
      );
    }
    if (showCompletedBy) {
      rowElements.push(
        <TableCell>{processInstanceTask.completed_by_username}</TableCell>,
      );
    }
    if (showDateStarted) {
      rowElements.push(
        <TableCell>
          <FormattedDateTime
            seconds={processInstanceTask.created_at_in_seconds}
          />
        </TableCell>,
      );
    }
    if (showLastUpdated) {
      rowElements.push(
        <TableCell
          title={
            DateAndTimeService.convertSecondsToFormattedDateTimeWithTimezone(
              processInstanceTask.updated_at_in_seconds,
            ) || '-'
          }
        >
          {TimeAgo.inWords(processInstanceTask.updated_at_in_seconds)}
        </TableCell>,
      );
    }
    if (showActionsColumn) {
      rowElements.push(
        <TableCell>{getActionButtons(processInstanceTask)}</TableCell>,
      );
    }
    return <TableRow key={processInstanceTask.id}>{rowElements}</TableRow>;
  };

  const getTableHeaders = () => {
    let tableHeaders = [];
    if (showProcessId) {
      tableHeaders.push(t('id'));
    }
    if (showProcessModelIdentifier) {
      tableHeaders.push(t('process'));
    }
    tableHeaders.push(t('task'));
    if (showStartedBy) {
      tableHeaders.push(t('started_by'));
    }
    if (showWaitingOn) {
      tableHeaders.push(t('waiting_for'));
    }
    if (showCompletedBy) {
      tableHeaders.push(t('completed_by'));
    }
    if (showDateStarted) {
      tableHeaders.push(t('date_started'));
    }
    if (showLastUpdated) {
      tableHeaders.push(t('last_updated'));
    }
    if (showActionsColumn) {
      tableHeaders = tableHeaders.concat([t('actions')]);
    }
    return tableHeaders;
  };

  const buildTable = () => {
    if (!tasks) {
      return null;
    }
    const tableHeaders = getTableHeaders();
    const rows = tasks.map((processInstanceTask: ProcessInstanceTask) => {
      return getTableRow(processInstanceTask);
    });
    return (
      <Table>
        <TableHead>
          <TableRow>
            {tableHeaders.map((tableHeader: string) => {
              return <TableCell>{tableHeader}</TableCell>;
            })}
          </TableRow>
        </TableHead>
        <TableBody>{rows}</TableBody>
      </Table>
    );
  };

  const tasksComponent = () => {
    if (pagination && pagination.total < 1) {
      return (
        <p className="no-results-message with-large-bottom-margin">
          {textToShowIfEmpty}
        </p>
      );
    }
    const { page, perPage } = getPageInfoFromSearchParams(
      searchParams,
      defaultPerPage,
      undefined,
      paginationQueryParamPrefix,
    );
    let tableElement = (
      <div className={paginationClassName}>{buildTable()}</div>
    );
    if (shouldPaginateTable) {
      tableElement = (
        <PaginationForTable
          page={page}
          perPage={perPage}
          perPageOptions={[defaultPerPage, 25]}
          pagination={pagination}
          tableToDisplay={buildTable()}
          paginationQueryParamPrefix={paginationQueryParamPrefix}
          paginationClassName={paginationClassName}
        />
      );
    }
    return tableElement;
  };

  const tableAndDescriptionElement = () => {
    if (!tableTitle) {
      return null;
    }
    if (showTableDescriptionAsTooltip) {
      return <h2 title={tableDescription}>{tableTitle}</h2>;
    }
    return (
      <>
        <h2>{tableTitle}</h2>
        <p className="data-table-description">{tableDescription}</p>
      </>
    );
  };

  if (tasks && (tasks.length > 0 || hideIfNoTasks === false)) {
    return (
      <>
        {formSubmissionModal()}
        {tableAndDescriptionElement()}
        {tasksComponent()}
      </>
    );
  }
  return null;
}

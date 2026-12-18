import React, { useLayoutEffect, useRef, useState } from 'react';
import { Alert, Button, Box, Typography } from '@mui/material';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

// Import from the extracted package
import {
  BpmnEditor,
  BpmnEditorRef,
  DecisionResultError,
  DiagramActionBar,
  DiagramZoomControls,
  ProcessReferencesDialog,
  DiagramNavigationBreadcrumbs,
} from '../../packages/bpmn-js-spiffworkflow-react/src';
import type {
  DiagramNavigationItem,
  DmnStatus,
} from '../../packages/bpmn-js-spiffworkflow-react/src';

import { modifyProcessIdentifierForPathParam } from '../helpers';
import { useUriListForPermissions } from '../hooks/UriListForPermissions';
import {
  PermissionsToCheck,
  ProcessModel,
  ProcessReference,
  BasicTask,
} from '../interfaces';
import { usePermissionFetcher } from '../hooks/PermissionService';
import ProcessInstanceRun from './ProcessInstanceRun';
import ConfirmButton from './ConfirmButton';
import { TASK_METADATA } from '../config';
import { spiffBpmnApiService } from '../services/SpiffBpmnApiService';
import DateAndTimeService from '../services/DateAndTimeService';

type OwnProps = {
  modifiedProcessModelId: string;
  diagramType: string;
  activeUserElement?: React.ReactElement;
  callers?: ProcessReference[];
  diagramXML?: string | null;
  savedDmnXML?: string;
  rejectedDmnXML?: string;
  disableSaveButton?: boolean;
  fileName?: string;
  hasUnsavedChanges?: boolean;
  isPrimaryFile?: boolean;
  processModel?: ProcessModel | null;
  onCallActivityOverlayClick?: (..._args: any[]) => any;
  onDataStoresRequested?: (..._args: any[]) => any;
  onDeleteFile?: (..._args: any[]) => any;
  onDmnFilesRequested?: (..._args: any[]) => any;
  onElementClick?: (..._args: any[]) => any;
  onElementsChanged?: (..._args: any[]) => any;
  onJsonSchemaFilesRequested?: (..._args: any[]) => any;
  onLaunchBpmnEditor?: (..._args: any[]) => any;
  onLaunchDmnEditor?: (..._args: any[]) => any;
  onLaunchJsonSchemaEditor?: (..._args: any[]) => any;
  onLaunchMarkdownEditor?: (..._args: any[]) => any;
  onLaunchScriptEditor?: (..._args: any[]) => any;
  onLaunchMessageEditor?: (..._args: any[]) => any;
  onMessagesRequested?: (..._args: any[]) => any;
  onSearchProcessModels?: (..._args: any[]) => any;
  onServiceTasksRequested?: (..._args: any[]) => any;
  onSetPrimaryFile?: (..._args: any[]) => any;
  saveDiagram?: (..._args: any[]) => any;
  saveTooltip?: React.ReactNode;
  tasks?: BasicTask[] | null;
  url?: string;
  navigationStack?: DiagramNavigationItem[];
  onNavigate?: (index: number) => void;
  lastSaved?: string | null;
};

export default function ReactDiagramEditor({
  activeUserElement,
  callers,
  diagramType,
  diagramXML,
  savedDmnXML,
  rejectedDmnXML,
  disableSaveButton,
  fileName,
  hasUnsavedChanges,
  isPrimaryFile,
  processModel,
  onCallActivityOverlayClick,
  onDataStoresRequested,
  onDeleteFile,
  onDmnFilesRequested,
  onElementClick,
  onElementsChanged,
  onJsonSchemaFilesRequested,
  onLaunchBpmnEditor,
  onLaunchDmnEditor,
  onLaunchJsonSchemaEditor,
  onLaunchMarkdownEditor,
  onLaunchScriptEditor,
  onLaunchMessageEditor,
  onMessagesRequested,
  onSearchProcessModels,
  onServiceTasksRequested,
  onSetPrimaryFile,
  modifiedProcessModelId,
  saveDiagram,
  saveTooltip,
  tasks,
  url,
  navigationStack,
  onNavigate,
  lastSaved,
}: OwnProps) {
  const bpmnEditorRef = useRef<BpmnEditorRef>(null);
  const [showingReferences, setShowingReferences] = useState(false);
  const [serializationError, setSerializationError] = useState<Error | null>(
    null,
  );
  const diagramKey = JSON.stringify([
    modifiedProcessModelId,
    fileName,
    diagramType,
  ]);
  const diagramGeneration = useRef(0);
  const [dmnStatus, setDmnStatus] = useState<DmnStatus>('loading');
  const sourceOnly =
    diagramType === 'dmn' && typeof dmnStatus === 'object' ? dmnStatus : null;
  // The rendering XML can include a failed PUT. Only the server response
  // confirms which revision was saved. New files have only the import source.
  const sourceXML = sourceOnly
    ? (savedDmnXML ?? sourceOnly.original)
    : undefined;
  const dmnSaveDisabled = diagramType === 'dmn' && dmnStatus !== 'editable';
  useLayoutEffect(() => {
    setDmnStatus('loading');
  }, [diagramKey, diagramXML]);

  useLayoutEffect(() => {
    setSerializationError(null);
    // Ignore pending operations when leaving, even if the same file reopens.
    return () => {
      diagramGeneration.current += 1;
    };
  }, [diagramKey]);

  const { targetUris } = useUriListForPermissions();
  const permissionRequestData: PermissionsToCheck = {};

  if (diagramType !== 'readonly') {
    permissionRequestData[targetUris.processModelShowPath] = ['PUT'];
    permissionRequestData[targetUris.processModelFileShowPath] = [
      'POST',
      'GET',
      'PUT',
      'DELETE',
    ];
  }

  const { ability } = usePermissionFetcher(permissionRequestData);
  const canDownload = ability.can('GET', targetUris.processModelFileShowPath);
  const canRecover =
    canDownload &&
    diagramType === 'bpmn' &&
    serializationError instanceof DecisionResultError;
  const navigate = useNavigate();
  const { t } = useTranslation();

  const zoom = (amount: number) => {
    bpmnEditorRef.current?.zoom(amount);
  };

  async function serializeDiagram(mode: 'checked' | 'recovery' = 'checked') {
    if (mode === 'recovery' && !canRecover) {
      return undefined;
    }
    const generation = diagramGeneration.current;
    if (mode === 'checked') {
      setSerializationError(null);
    }
    try {
      const editor = bpmnEditorRef.current;
      const xml =
        mode === 'recovery'
          ? await editor?.getRecoveryXML()
          : await editor?.getXML();
      return generation === diagramGeneration.current ? xml : undefined;
    } catch (error) {
      if (generation === diagramGeneration.current) {
        setSerializationError(
          error instanceof Error ? error : new Error(String(error)),
        );
      }
      return undefined;
    }
  }

  async function handleSave() {
    if (!saveDiagram || dmnSaveDisabled) {
      return;
    }
    const xml = await serializeDiagram();
    if (xml) {
      saveDiagram(xml);
    }
  }

  function handleDelete() {
    if (onDeleteFile) {
      onDeleteFile(fileName);
    }
  }

  function handleSetPrimaryFile() {
    if (onSetPrimaryFile) {
      onSetPrimaryFile(fileName);
    }
  }

  const downloadXmlFile = async (mode: 'checked' | 'recovery' | 'draft') => {
    if (!canDownload) {
      return;
    }
    const xml =
      mode === 'draft'
        ? rejectedDmnXML
        : (sourceXML ?? (await serializeDiagram(mode)));
    if (xml) {
      const element = document.createElement('a');
      const file = new Blob([xml], {
        type: 'application/xml',
      });
      const name = fileName || `${modifiedProcessModelId}.${diagramType}`;
      const objectUrl = URL.createObjectURL(file);
      element.href = objectUrl;
      element.download = name;
      if (mode === 'recovery') {
        element.download = `${name.replace(/\.bpmn$/i, '')}.recovery.xml`;
      } else if (mode === 'draft') {
        element.download = `${name.replace(/\.dmn$/i, '')}.draft.dmn`;
      }
      document.body.appendChild(element);
      element.click();

      // Clean up: revoke URL and remove element after download starts
      setTimeout(() => {
        URL.revokeObjectURL(objectUrl);
        document.body.removeChild(element);
      }, 100);
    }
  };

  const viewXml = () => {
    navigate(`/process-models/${modifiedProcessModelId}/form/${fileName}`);
  };

  const canViewXml = fileName !== undefined;

  const showReferences = () => {
    if (!callers) {
      return null;
    }
    return (
      <ProcessReferencesDialog
        open={showingReferences}
        onClose={() => setShowingReferences(false)}
        title={t('diagram_process_model_references')}
        references={callers}
        buildHref={(ref) =>
          `/process-models/${modifyProcessIdentifierForPathParam(
            ref.relative_location,
          )}`
        }
      />
    );
  };

  const getReferencesButton = () => {
    if (callers && callers.length > 0) {
      let buttonText = t('diagram_references_count', { count: 1 });
      if (callers.length > 1) {
        buttonText = t('diagram_references_count_plural', {
          count: callers.length,
        });
      }
      return (
        <Button variant="contained" onClick={() => setShowingReferences(true)}>
          {buttonText}
        </Button>
      );
    }
    return null;
  };

  // Shows the process model author when the current file was last saved to
  // disk. Renders nothing until there is a valid timestamp (e.g. a brand new,
  // never-saved file). See issue #1642.
  const buildLastSavedElement = () => {
    if (!lastSaved) {
      return null;
    }
    const lastSavedSeconds = Date.parse(lastSaved) / 1000;
    if (Number.isNaN(lastSavedSeconds)) {
      return null;
    }
    const formattedDateTime =
      DateAndTimeService.convertSecondsToFormattedDateTime(lastSavedSeconds);
    if (!formattedDateTime) {
      return null;
    }
    return (
      <Typography
        variant="body2"
        color="text.secondary"
        data-testid="diagram-last-saved"
      >
        {t('diagram_last_saved', { datetime: formattedDateTime })}
      </Typography>
    );
  };

  const userActionOptions = () => {
    if (diagramType === 'readonly') {
      return null;
    }

    const deleteButton =
      fileName && !isPrimaryFile ? (
        <ConfirmButton
          description={t('delete_file_description', { file: fileName })}
          onConfirmation={handleDelete}
          buttonLabel={t('delete')}
        />
      ) : null;

    const processInstanceRun = processModel ? (
      <ProcessInstanceRun processModel={processModel} />
    ) : null;

    const lastSavedElement = buildLastSavedElement();

    return (
      <DiagramActionBar
        canSave={ability.can('PUT', targetUris.processModelFileShowPath)}
        onSave={handleSave}
        saveDisabled={disableSaveButton || dmnSaveDisabled}
        saveLabel={t('save')}
        saveRequiresAttention={hasUnsavedChanges}
        saveTooltip={saveTooltip}
        canDelete={ability.can('DELETE', targetUris.processModelFileShowPath)}
        deleteButton={deleteButton}
        canSetPrimary={
          !!onSetPrimaryFile &&
          !isPrimaryFile &&
          ability.can('PUT', targetUris.processModelShowPath)
        }
        onSetPrimary={handleSetPrimaryFile}
        setPrimaryLabel={t('diagram_set_as_primary_file')}
        referencesButton={getReferencesButton()}
        lastSavedElement={lastSavedElement}
        processInstanceRun={processInstanceRun}
        activeUserElement={
          ability.can('PUT', targetUris.processModelFileShowPath)
            ? activeUserElement
            : null
        }
      />
    );
  };

  const diagramControlButtons = () => {
    return (
      <DiagramZoomControls
        onZoomIn={() => zoom(1)}
        onZoomOut={() => zoom(-1)}
        onZoomFit={() => zoom(0)}
        zoomInLabel={t('diagram_zoom_in')}
        zoomOutLabel={t('diagram_zoom_out')}
        zoomFitLabel={t('diagram_zoom_fit')}
      />
    );
  };

  return (
    <>
      <Box
        className="process-model-header"
        sx={{
          display: 'flex',
          flexWrap: 'wrap',
          rowGap: 2,
          alignItems: 'center',
          justifyContent: 'space-between',
          p: 1,
          borderBottom: 1,
          borderColor: 'divider',
          backgroundColor: 'background.paper',
        }}
        data-testid="process-model-file-show"
        data-filename={fileName}
      >
        <Box
          sx={{
            display: 'flex',
            alignItems: 'center',
            gap: 1,
            flex: '1 1 auto',
            flexWrap: 'wrap',
            minWidth: 0,
          }}
        >
          {navigationStack && onNavigate && (
            <DiagramNavigationBreadcrumbs
              stack={navigationStack}
              onNavigate={onNavigate}
              onDownload={() => downloadXmlFile('checked')}
              onViewXml={viewXml}
              canDownload={canDownload}
              canViewXml={
                canViewXml &&
                ability.can('GET', targetUris.processModelFileShowPath)
              }
              downloadLabel={t('diagram_download')}
              viewXmlLabel={t('diagram_view_xml')}
            />
          )}
          {!sourceOnly && diagramControlButtons()}
        </Box>
        <Box
          sx={{
            display: 'flex',
            alignItems: 'center',
            gap: 1,
            flex: '0 1 auto',
            flexWrap: 'wrap',
            justifyContent: 'flex-end',
          }}
        >
          <div
            className="diagram-toolbar__left"
            style={{ position: 'static', padding: 0 }}
          >
            {userActionOptions()}
          </div>
        </Box>
      </Box>
      {serializationError && !sourceOnly && (
        <Alert severity="error">
          {serializationError.message}
          {canRecover && (
            <>
              <Typography variant="body2">
                {t('diagram_recovery_warning')}
              </Typography>
              <Button
                sx={{ mt: 1 }}
                color="inherit"
                variant="outlined"
                size="small"
                onClick={() => downloadXmlFile('recovery')}
              >
                {t('diagram_download_recovery')}
              </Button>
            </>
          )}
        </Alert>
      )}
      {showReferences()}
      {sourceOnly ? (
        <>
          <Alert severity="warning">
            {t('diagram_dmn_source_only')}
            {canDownload && rejectedDmnXML && (
              <Button
                color="inherit"
                size="small"
                variant="outlined"
                sx={{ ml: 1 }}
                onClick={() => downloadXmlFile('draft')}
              >
                {t('diagram_dmn_download_draft')}
              </Button>
            )}
          </Alert>
          <Box
            component="textarea"
            aria-label={t('diagram_dmn_original')}
            readOnly
            value={sourceXML}
            spellCheck={false}
            sx={{
              p: 2,
              width: '100%',
              height: '100%',
              minHeight: 320,
              fontFamily: 'monospace',
              color: 'text.primary',
              bgcolor: 'background.paper',
            }}
          />
        </>
      ) : (
        <BpmnEditor
          key={diagramKey}
          onDmnStatus={setDmnStatus}
          ref={bpmnEditorRef}
          apiService={spiffBpmnApiService}
          modifiedProcessModelId={modifiedProcessModelId}
          diagramType={diagramType as 'bpmn' | 'dmn' | 'readonly'}
          diagramXML={diagramXML}
          fileName={fileName}
          tasks={tasks}
          url={url}
          taskMetadataKeys={TASK_METADATA}
          onCallActivityOverlayClick={onCallActivityOverlayClick}
          onDataStoresRequested={onDataStoresRequested}
          onDmnFilesRequested={onDmnFilesRequested}
          onElementClick={onElementClick}
          onElementsChanged={onElementsChanged}
          onJsonSchemaFilesRequested={onJsonSchemaFilesRequested}
          onLaunchBpmnEditor={onLaunchBpmnEditor}
          onLaunchDmnEditor={onLaunchDmnEditor}
          onLaunchJsonSchemaEditor={onLaunchJsonSchemaEditor}
          onLaunchMarkdownEditor={onLaunchMarkdownEditor}
          onLaunchScriptEditor={onLaunchScriptEditor}
          onLaunchMessageEditor={onLaunchMessageEditor}
          onMessagesRequested={onMessagesRequested}
          onSearchProcessModels={onSearchProcessModels}
          onServiceTasksRequested={onServiceTasksRequested}
        />
      )}
    </>
  );
}

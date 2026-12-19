import { Ability } from '@casl/ability';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import ErrorDisplay from '../components/ErrorDisplay';
import APIErrorProvider from '../contexts/APIErrorContext';
import HttpService from '../services/HttpService';
import UserService from '../services/UserService';
import ProcessModelEditDiagram from './ProcessModelEditDiagram';

// Use the bundled DMN editor in jsdom. The BPMN plugins require a browser.
vi.mock('bpmn-js/lib/Modeler', () => ({ default: class {} }));
vi.mock('bpmn-js/lib/Viewer', () => ({ default: class {} }));
vi.mock('bpmn-js-spiffworkflow/app/spiffworkflow', () => ({ default: {} }));
vi.mock('bpmn-js-properties-panel', () => ({
  BpmnPropertiesPanelModule: {},
  BpmnPropertiesProviderModule: {},
}));
vi.mock('dmn-js-properties-panel', () => ({
  DmnPropertiesPanelModule: {},
  DmnPropertiesProviderModule: {},
}));
vi.mock('bpmn-js-cli', () => ({ default: {} }));
vi.mock('dmn-js/lib/Modeler', async () => ({
  // @ts-expect-error The bundled modeler ships without type declarations.
  default: (await import('dmn-js/dist/dmn-modeler.production.min')).default,
}));
vi.mock('../components/ActiveUsers', () => ({ default: () => null }));
vi.mock(
  '../../packages/bpmn-js-spiffworkflow-react/src/components/BpmnEditor',
  async (importOriginal) => {
    const { default: Editor } =
      await importOriginal<
        typeof import('../../packages/bpmn-js-spiffworkflow-react/src/components/BpmnEditor')
      >();
    return {
      default: (props: React.ComponentProps<typeof Editor>) =>
        props.diagramType === 'bpmn' ? null : <Editor {...props} />,
    };
  },
);
const ability = new Ability([{ action: 'manage', subject: 'all' }]);
vi.mock('../hooks/PermissionService', () => ({
  usePermissionFetcher: () => ({ ability }),
}));

const decisionName = 'Decision name';
const sourceLabel = 'DMN source';
const original = readFileSync('test/dmn-interchange/quality.dmn', 'utf8');
const readOnly = (id: string) =>
  original.replace('<decision ', `<!--${id}--><decision `);
const first = '/process-models/first/files/a.dmn';
const second = '/process-models/second/files/a.dmn';
const other = '/process-models/second/files/b.dmn';

function openEditor() {
  vi.stubGlobal(
    'Worker',
    class {
      terminate() {}
    },
  );
  const calls: Parameters<typeof HttpService.makeCallToBackend>[0][] = [];
  vi.spyOn(HttpService, 'makeCallToBackend').mockImplementation((call) => {
    if (
      /^\/(process-models|message-models|processes\/callers)\//.test(call.path)
    ) {
      calls.push(call);
    } else {
      call.successCallback(
        call.path === '/script-assist/enabled' ? { ok: false } : [],
      );
    }
  });
  const router = createMemoryRouter([
    { path: '/', element: null },
    {
      path: '/process-models/:process_model_id/files/:file_name?',
      element: <ProcessModelEditDiagram />,
    },
  ]);
  render(
    <APIErrorProvider>
      <ErrorDisplay />
      <RouterProvider router={router} />
    </APIErrorProvider>,
  );
  const take = (path: string) => {
    const index = calls.findIndex((call) => call.path === path);
    expect(index, path).toBeGreaterThanOrEqual(0);
    return calls.splice(index, 1)[0];
  };
  const visit = async (path: string) => {
    await act(() => router.navigate(path));
    const id = path.split('/')[2];
    const model = take(`/process-models/${id}?include_file_references=true`);
    const file = take(path);
    const metadata = {
      id,
      display_name: id,
      files: [],
      parent_groups: [],
      actions: { read: true },
    };
    return {
      model: () => act(() => model.successCallback(metadata)),
      file: (xml: string, hash = id) =>
        act(async () => {
          file.successCallback({
            name: path.split('/').pop(),
            process_model_id: id,
            bpmn_process_ids: path.endsWith('.bpmn') ? [id] : undefined,
            file_contents: xml,
            file_contents_hash: hash,
          });
        }),
      fail: () => act(() => file.failureCallback?.({ message: 'Load failed' })),
    };
  };
  const save = async () => {
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls).toHaveLength(1));
    return calls.shift()!;
  };
  const open = async (path: string) => {
    const current = await visit(path);
    current.model();
    await current.file(original);
    return screen.findByLabelText(decisionName);
  };
  return { visit, save, open, calls, take };
}

async function download(expectedName: string) {
  const createObjectURL = vi.fn((_file: Blob) => 'blob:test');
  vi.stubGlobal(
    'URL',
    class extends URL {
      static readonly createObjectURL = createObjectURL;
      static readonly revokeObjectURL = vi.fn();
    },
  );
  const click = vi
    .spyOn(HTMLAnchorElement.prototype, 'click')
    .mockImplementation(() => {});
  fireEvent.click(screen.getByTestId('diagram-file-chip'));
  fireEvent.click(screen.getByRole('menuitem', { name: 'Download' }));
  await waitFor(() => expect(click).toHaveBeenCalledOnce());
  const reader = new FileReader();
  reader.readAsText(createObjectURL.mock.calls[0][0]);
  await waitFor(() => expect(reader.readyState).toBe(FileReader.DONE));
  expect(click.mock.contexts[0]).toHaveProperty('download', expectedName);
  return reader.result;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('clears the old file and downloads only the selected source after a late response', async () => {
  const { visit } = openEditor();
  const a = await visit(first);
  a.model();
  await a.file(readOnly('first'));
  expect(await screen.findByLabelText(sourceLabel)).toHaveValue(
    readOnly('first'),
  );

  const b = await visit(second);
  expect(screen.queryByTestId('process-model-file-show')).toBeNull();
  expect(screen.queryByLabelText(sourceLabel)).toBeNull();
  const c = await visit(other);
  c.model();
  await c.file(readOnly('current'));
  expect(await screen.findByLabelText(sourceLabel)).toHaveValue(
    readOnly('current'),
  );
  b.model();
  await b.file(readOnly('late'));
  expect(screen.getByLabelText(sourceLabel)).toHaveValue(readOnly('current'));
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

  expect(await download('b.dmn')).toBe(readOnly('current'));
});

it('ignores a late model and file error for the same filename in another model', async () => {
  const { visit } = openEditor();
  const old = await visit(first);
  const current = await visit(second);
  await current.file(readOnly('second'));
  expect(screen.queryByTestId('process-model-file-show')).toBeNull();
  current.model();
  await screen.findByLabelText(sourceLabel);
  old.model();
  old.fail();
  expect(screen.getByTestId('process-model-breadcrumb-link')).toHaveTextContent(
    'second',
  );
  expect(screen.getByLabelText(sourceLabel)).toHaveValue(readOnly('second'));
  expect(screen.queryByText('Load failed')).toBeNull();
});

it('uses the reopened file and its hash after an intervening load fails', async () => {
  const { visit, save } = openEditor();
  const old = await visit(first);
  const failed = await visit(second);
  failed.model();
  failed.fail();
  expect(screen.getByText('Load failed')).toBeInTheDocument();
  expect(screen.queryByTestId('process-model-file-show')).toBeNull();
  const current = await visit(first);
  current.model();
  await current.file(original, 'current');
  await screen.findByLabelText(decisionName);
  expect(screen.queryByText('Load failed')).toBeNull();
  old.model();
  await old.file(original.replace('Quality score', 'Old score'), 'stale');
  const request = await save();
  expect(request.path).toBe(first + '?file_contents_hash=current');
  expect(request.httpMethod).toBe('PUT');
  const reader = new FileReader();
  reader.readAsText(request.postBody.get('file'));
  await waitFor(() => expect(reader.result).toContain('name="Quality score"'));
});

it('ignores a late save confirmation and uses the open file and its hash', async () => {
  const { open, save, calls } = openEditor();
  await open(first);
  const pending = await save();
  await open(second);
  act(() =>
    pending.successCallback({ name: 'a.dmn', file_contents_hash: 'old' }),
  );
  expect(screen.queryByText('Changes to the file were saved.')).toBeNull();
  expect(calls).toHaveLength(0);
  expect((await save()).path).toBe(second + '?file_contents_hash=second');
});

it.each(['save', 'validation'])(
  'shows %s errors only for the open diagram',
  async (stage) => {
    const { open, save, calls } = openEditor();
    const request = async (path: string) => {
      await open(path);
      const upload = await save();
      if (stage === 'save') {
        return upload;
      }
      act(() =>
        upload.successCallback({ name: 'a.dmn', file_contents_hash: 'new' }),
      );
      const validation = calls.shift()!;
      expect(validation.path).toBe(path.split('/files/')[0] + '/validate');
      return validation;
    };
    const old = await request(first);
    const current = await request(second);
    act(() =>
      current.failureCallback?.({
        message: 'Current error',
        file_name: 'dependency.dmn',
      }),
    );
    act(() => old.failureCallback?.({ message: 'Previous error' }));
    expect(
      screen.getByText(/Current error/).closest('[role=alert]'),
    ).toHaveTextContent('dependency.dmn');
    expect(screen.queryByText(/Previous error/)).toBeNull();
  },
);

it('keeps a rejected edit on the open canvas and in its normal download', async () => {
  const { open, save } = openEditor();
  const name = await open(second);
  name.scroll = vi.fn();
  name.innerText = 'Submitted score';
  fireEvent.input(name);
  fireEvent.blur(name);
  const upload = await save();
  act(() => upload.failureCallback?.({ message: 'File already changed' }));
  expect(screen.getByRole('alert')).toHaveTextContent('File already changed');
  expect(await download('a.dmn')).toContain('name="Submitted score"');
});

it('ignores a signed-in 403 from an earlier visit and preserves public sign-out', async () => {
  const { open, save } = openEditor();
  await open(first);
  const pending = await save();
  await open(second);
  await open(first);
  act(() => pending.onUnauthorized!({ message: 'Write denied' }));
  expect(screen.queryByRole('alert')).toBeNull();
  vi.spyOn(UserService, 'isPublicUser').mockReturnValue(true);
  expect((await save()).onUnauthorized).toBeUndefined();
});

it('keeps callers and message checks with their BPMN file', async () => {
  const { visit, calls, take } = openEditor();
  const a = await visit(first.replace('.dmn', '.bpmn'));
  a.model();
  await a.file('<definitions><event messageRef="oldMessage"/></definitions>');
  const messages = take('/message-models/first');
  const callers = take('/processes/callers/first');
  const b = await visit(second.replace('.dmn', '.bpmn'));
  expect(calls).toHaveLength(0);
  b.model();
  await b.file('<definitions><event messageRef="newMessage"/></definitions>');
  act(() => take('/message-models/second').successCallback({ messages: [] }));
  expect(screen.getByTestId('message-model-changed')).toHaveTextContent(
    'newMessage',
  );
  act(() => {
    messages.successCallback({ messages: [] });
    callers.successCallback([
      {
        identifier: 'first',
        display_name: 'First',
        relative_location: 'first',
        file_name: 'a.bpmn',
      },
    ]);
  });
  expect(screen.getByTestId('message-model-changed')).toHaveTextContent(
    'newMessage',
  );
  expect(screen.queryByRole('button', { name: '1 reference' })).toBeNull();
});

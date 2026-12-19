import { Ability } from '@casl/ability';
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { readFileSync } from 'node:fs';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import ErrorDisplay from '../components/ErrorDisplay';
import APIErrorProvider from '../contexts/APIErrorContext';
import HttpService from '../services/HttpService';
import UserService from '../services/UserService';
import { spiffBpmnApiService } from '../services/SpiffBpmnApiService';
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
const all = [{ action: 'manage', subject: 'all' }];
const ability = new Ability(all);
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

const conflict = {
  error_code: 'process_model_file_has_changed',
  message: 'File already changed',
};
const recovery = { name: 'Download recovery copy' };
const retryPermission = { name: 'Retry download permission check' };

function openEditor(canDownload = (_path: string) => true) {
  vi.stubGlobal(
    'Worker',
    class {
      terminate() {}
    },
  );
  const calls: Parameters<typeof HttpService.makeCallToBackend>[0][] = [];
  vi.spyOn(HttpService, 'makeCallToBackend').mockImplementation((call) => {
    if (call.path === '/permissions-check') {
      const [path] = Object.keys(call.postBody.requests_to_check);
      expect(call.postBody.requests_to_check).toEqual({ [path]: ['GET'] });
      call.successCallback({ results: { [path]: { GET: canDownload(path) } } });
    } else if (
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
  const visit = async (path: string) => {
    await act(() => router.navigate(path));
    const requests = calls.splice(0);
    calls.push(
      ...requests.filter((call) => !call.path.startsWith('/process-models/')),
    );
    const file = requests.find((call) => call.path === path)!;
    const model = requests.find((call) =>
      call.path.includes('?include_file_references'),
    )!;
    const id = path.split('/')[2];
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
  const submit = async (path: string) => {
    const current = await visit(path);
    current.model();
    await current.file(original);
    await screen.findByLabelText(decisionName);
    return save();
  };
  return { visit, save, submit, calls };
}

function watchDownloads() {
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
  return { click, createObjectURL };
}

afterEach(() => {
  vi.restoreAllMocks();
  ability.update(all);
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

  const { click, createObjectURL } = watchDownloads();
  fireEvent.click(screen.getByTestId('diagram-file-chip'));
  fireEvent.click(screen.getByRole('menuitem', { name: 'Download' }));
  expect(click.mock.contexts[0]).toHaveProperty('download', 'b.dmn');
  const reader = new FileReader();
  reader.readAsText(createObjectURL.mock.calls[0][0]);
  await waitFor(() => expect(reader.result).toBe(readOnly('current')));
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
  expect.soft(request.path).toBe(first + '?file_contents_hash=current');
  expect(request.httpMethod).toBe('PUT');
  const reader = new FileReader();
  reader.readAsText(request.postBody.get('file'));
  await waitFor(() => expect(reader.result).toContain('name="Quality score"'));
});

it('ignores a save confirmation and hash from the previous file', async () => {
  const { visit, save, submit, calls } = openEditor();
  const pending = await submit(first);
  const b = await visit(second);
  b.model();
  await b.file(original);
  await screen.findByLabelText(decisionName);
  act(() =>
    pending.successCallback({ name: 'a.dmn', file_contents_hash: 'old' }),
  );
  expect(screen.queryByText('Changes to the file were saved.')).toBeNull();
  const validation = calls.shift()!;
  expect(validation.path).toBe('/process-models/first/validate');
  act(() => validation.failureCallback?.({ message: 'Invalid decision' }));
  expect(screen.getByRole('alert')).toHaveTextContent('first');
  expect(screen.getByRole('alert')).not.toHaveTextContent('a.dmn');
  expect(screen.getByRole('alert')).toHaveTextContent('Invalid decision');
  expect((await save()).path).toBe(second + '?file_contents_hash=second');
});

it.each([403, 409])(
  'recovers the immediate edit after a late HTTP %i without changing the selected file',
  async (status) => {
    const send = HttpService.makeCallToBackend;
    const { visit, save } = openEditor();
    const a = await visit(first);
    a.model();
    await a.file(original);
    const name = await screen.findByLabelText(decisionName);
    name.scroll = vi.fn();
    name.innerText = 'Submitted score';
    fireEvent.input(name);
    fireEvent.blur(name);
    const pending = await save();
    const b = await visit(second);
    b.model();
    await b.file(readOnly('second'));
    await screen.findByLabelText(sourceLabel);

    // Use the real HTTP callbacks. A 403 takes a different path from a 409.
    const message = status === 403 ? 'Write denied' : conflict.message;
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(Response.json({ message }, { status })),
    );
    send(pending);
    expect(
      (await screen.findByText(message)).closest('[role=alert]'),
    ).toHaveTextContent('first/a.dmn');
    const { click, createObjectURL } = watchDownloads();
    fireEvent.click(screen.getByRole('button', recovery));
    expect(click.mock.contexts[0]).toHaveProperty('download', 'a.dmn');
    const copy = createObjectURL.mock.calls[0][0];
    expect(copy).toBe(pending.postBody.get('file'));
    const reader = new FileReader();
    reader.readAsText(copy);
    await waitFor(() =>
      expect(reader.result).toContain('name="Submitted score"'),
    );
    expect(screen.getByLabelText(sourceLabel)).toHaveValue(readOnly('second'));
  },
);

it('retries a failed permission check after navigation and recovers only the submitted file', async () => {
  const send = HttpService.makeCallToBackend;
  const permitted = vi.fn((path: string) => path === '/v1.0' + first);
  const { submit, visit } = openEditor(permitted);
  const upload = await submit(first);
  const { createObjectURL } = watchDownloads();
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Offline')));
  vi.mocked(HttpService.makeCallToBackend).mockImplementationOnce(send);
  act(() => upload.failureCallback?.(conflict));
  await screen.findByRole('button', retryPermission);
  expect(screen.queryByRole('button', recovery)).toBeNull();

  const current = await visit(second);
  current.model();
  await current.file(readOnly('second'));
  await screen.findByLabelText(sourceLabel);
  fireEvent.click(screen.getByRole('button', retryPermission));
  expect(permitted).toHaveBeenCalledExactlyOnceWith('/v1.0' + first);
  expect(createObjectURL).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole('button', recovery));
  expect(permitted).toHaveBeenCalledTimes(2);
  expect(createObjectURL).toHaveBeenCalledOnce();
  expect(createObjectURL.mock.calls[0][0]).toBe(upload.postBody.get('file'));
  expect(screen.getByLabelText(sourceLabel)).toHaveValue(readOnly('second'));
});

it('withdraws download when the click check fails and a retry is denied', async () => {
  let allowed = true;
  const { submit } = openEditor(() => allowed);
  const upload = await submit(first);
  const { createObjectURL } = watchDownloads();
  act(() => upload.failureCallback?.(conflict));
  vi.mocked(HttpService.makeCallToBackend).mockImplementationOnce((call) =>
    call.failureCallback?.({ message: 'Service unavailable' }),
  );
  fireEvent.click(screen.getByRole('button', recovery));
  expect(screen.queryByRole('button', recovery)).toBeNull();
  allowed = false;
  fireEvent.click(screen.getByRole('button', retryPermission));
  expect(screen.queryByRole('button', retryPermission)).toBeNull();
  expect(screen.queryByRole('button', recovery)).toBeNull();
  expect(createObjectURL).not.toHaveBeenCalled();
});

it('discards a pending recovery download when the alert is closed', async () => {
  const { submit } = openEditor();
  const upload = await submit(first);
  act(() => upload.failureCallback?.(conflict));
  const { createObjectURL } = watchDownloads();
  const check = vi
    .mocked(HttpService.makeCallToBackend)
    .mockImplementationOnce(() => {});
  fireEvent.click(screen.getByRole('button', recovery));
  const pending = check.mock.lastCall![0];
  expect(screen.getByRole('button', recovery)).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: 'Close' }));
  act(() =>
    pending.successCallback({ results: { ['/v1.0' + first]: { GET: true } } }),
  );
  expect(createObjectURL).not.toHaveBeenCalled();
  expect(screen.queryByRole('alert')).toBeNull();
});

it('leaves public-session sign-out on a 403 to the HTTP service', async () => {
  vi.spyOn(UserService, 'isPublicUser').mockReturnValue(true);
  const { submit } = openEditor();
  const upload = await submit(first);
  expect(upload.onUnauthorized).toBeUndefined();
  act(() => upload.failureCallback?.(conflict));
  const check = vi.mocked(HttpService.makeCallToBackend).mock.lastCall![0];
  expect(check.path).toBe('/permissions-check');
  expect(check.onUnauthorized).toBeUndefined();
});

it('shows a load error alongside a rejected save, even in the same render', async () => {
  const { visit, submit } = openEditor();
  const pending = await submit(first);
  const b = await visit(second);
  b.model();
  act(() => {
    pending.failureCallback?.(conflict);
    b.fail();
  });
  expect(screen.getByText('Load failed')).toBeInTheDocument();
  expect(
    screen.getByRole('button', recovery).closest('[role=alert]'),
  ).toHaveTextContent('first/a.dmn');
  expect(screen.queryByTestId('process-model-file-show')).toBeNull();
});

it('keeps each rejected upload across navigation until dismissed separately', async () => {
  const { submit, visit } = openEditor();
  const a = await submit(first);
  act(() => a.failureCallback?.(conflict));
  const b = await submit(second);
  act(() => b.failureCallback?.(conflict));
  const c = await visit(other);
  c.fail();
  const { createObjectURL } = watchDownloads();
  for (const request of [a, b]) {
    const button = screen.getAllByRole('button', recovery)[0];
    const alert = button.closest<HTMLElement>('[role=alert]')!;
    expect(alert).toHaveTextContent(request.path.split('/')[2] + '/a.dmn');
    fireEvent.click(button);
    expect(createObjectURL.mock.calls.at(-1)![0]).toBe(
      request.postBody.get('file'),
    );
    fireEvent.click(within(alert).getByRole('button', { name: 'Close' }));
  }
  expect(screen.queryByRole('button', recovery)).toBeNull();
  expect(screen.getByText('Load failed')).toBeInTheDocument();
});

it('keeps a recovery download through a validation and a partial save failure', async () => {
  const { submit, save, calls } = openEditor();
  const a = await submit(first);
  act(() => a.successCallback({ name: 'a.dmn', file_contents_hash: 'new' }));
  const validation = calls.shift()!;
  const b = await save();
  const c = await submit(second);
  act(() => b.failureCallback?.(conflict));
  act(() =>
    validation.failureCallback?.({
      message: 'Invalid model',
      file_name: 'dependency.bpmn',
    }),
  );
  expect(
    screen.getByText(/Invalid model/).closest('[role=alert]'),
  ).toHaveTextContent('dependency.bpmn');
  act(() =>
    c.failureCallback?.({
      error_code: 'process_model_cache_refresh_failed',
      message: 'Cache refresh failed',
    }),
  );
  expect(screen.getByText('Cache refresh failed')).toBeInTheDocument();
  const { createObjectURL } = watchDownloads();
  fireEvent.click(screen.getByRole('button', recovery));
  expect(createObjectURL.mock.calls[0][0]).toBe(b.postBody.get('file'));
});

it('checks the submitted filename and respects revoked download permission', async () => {
  vi.spyOn(spiffBpmnApiService, 'loadDiagramTemplate').mockResolvedValue(
    readFileSync('public/new_dmn_diagram.dmn', 'utf8').replace(
      /<dmndi:DMNDI>.*<\/dmndi:DMNDI>/s,
      '',
    ),
  );
  const path = '/v1.0/process-models/first/files/proposed.dmn';
  let permitted = true;
  const { visit, calls } = openEditor((url) => url === path && permitted);
  const creation = await visit('/process-models/first/files?file_type=dmn');
  creation.model();
  await screen.findByLabelText(decisionName);
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));
  fireEvent.change(await screen.findByLabelText('File Name:'), {
    target: { value: 'proposed' },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
  const upload = calls.shift()!;
  expect(upload.httpMethod).toBe('POST');
  act(() => upload.failureCallback?.(conflict));
  const button = await screen.findByRole('button', recovery);
  const { createObjectURL } = watchDownloads();
  permitted = false;
  fireEvent.click(button);
  expect(createObjectURL).not.toHaveBeenCalled();
  expect(screen.queryByRole('button', recovery)).toBeNull();
});

it.each([
  ['process_model_cache_refresh_failed', true],
  ['process_model_file_has_changed', false],
] as const)(
  'does not offer a rejected copy for %s with download permission %s',
  async (code, canDownload) => {
    const { submit } = openEditor(() => canDownload);
    const pending = await submit(first);
    // The editor can still have the grant it received when the file opened.
    expect(ability.can('GET', '/v1.0' + first)).toBe(true);
    act(() =>
      pending.failureCallback?.({ error_code: code, message: 'Save error' }),
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Save error');
    expect(screen.queryByText('Download recovery copy')).toBeNull();
  },
);

it('keeps callers and message checks with their BPMN file', async () => {
  const { visit, calls } = openEditor();
  const a = await visit(first.replace('.dmn', '.bpmn'));
  a.model();
  await a.file('<definitions><event messageRef="oldMessage"/></definitions>');
  const old = calls.splice(0);
  const messages = old.find((c) => c.path === '/message-models/first')!;
  const callers = old.find((c) => c.path === '/processes/callers/first')!;
  const b = await visit(second.replace('.dmn', '.bpmn'));
  expect.soft(calls).toHaveLength(0);
  b.model();
  await b.file('<definitions><event messageRef="newMessage"/></definitions>');
  act(() =>
    calls
      .findLast((c) => c.path === '/message-models/second')!
      .successCallback({ messages: [] }),
  );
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
  expect
    .soft(screen.getByTestId('message-model-changed'))
    .toHaveTextContent('newMessage');
  expect(screen.queryByRole('button', { name: '1 reference' })).toBeNull();
});

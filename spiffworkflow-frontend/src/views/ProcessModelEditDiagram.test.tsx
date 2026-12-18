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
import HttpService from '../services/HttpService';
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
const ability = { can: () => true };
vi.mock('../hooks/PermissionService', () => ({
  usePermissionFetcher: () => ({ ability }),
}));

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
    if (call.path.startsWith('/process-models/')) {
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
      path: '/process-models/:process_model_id/files/:file_name',
      element: <ProcessModelEditDiagram />,
    },
  ]);
  render(<RouterProvider router={router} />);
  const visit = async (path: string) => {
    await act(() => router.navigate(path));
    const requests = calls.splice(0);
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
  return { visit, save };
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
  expect(await screen.findByLabelText('DMN source')).toHaveValue(
    readOnly('first'),
  );

  const b = await visit(second);
  expect(screen.queryByTestId('process-model-file-show')).toBeNull();
  expect(screen.queryByLabelText('DMN source')).toBeNull();
  const c = await visit(other);
  c.model();
  await c.file(readOnly('current'));
  expect(await screen.findByLabelText('DMN source')).toHaveValue(
    readOnly('current'),
  );
  b.model();
  await b.file(readOnly('late'));
  expect(screen.getByLabelText('DMN source')).toHaveValue(readOnly('current'));
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();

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
  await screen.findByLabelText('DMN source');
  old.model();
  old.fail();
  expect(screen.getByTestId('process-model-breadcrumb-link')).toHaveTextContent(
    'second',
  );
  expect(screen.getByLabelText('DMN source')).toHaveValue(readOnly('second'));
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
  await screen.findByLabelText('Decision name');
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
  const { visit, save } = openEditor();
  const a = await visit(first);
  a.model();
  await a.file(original);
  await screen.findByLabelText('Decision name');
  const pending = await save();
  const b = await visit(second);
  b.model();
  await b.file(original);
  await screen.findByLabelText('Decision name');
  act(() =>
    pending.successCallback({ name: 'a.dmn', file_contents_hash: 'old' }),
  );
  expect(screen.queryByText('Changes to the file were saved.')).toBeNull();
  expect((await save()).path).toBe(second + '?file_contents_hash=second');
});

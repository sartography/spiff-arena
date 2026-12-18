import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { createRef } from 'react';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import { readFileSync } from 'node:fs';
import ReactDiagramEditor from './ReactDiagramEditor';
import HttpService from '../services/HttpService';
import { afterEach, describe, expect, it, vi } from 'vitest';
import BpmnEditor, {
  BpmnEditorRef,
} from '../../packages/bpmn-js-spiffworkflow-react/src/components/BpmnEditor';

const saved = vi.hoisted(() => ({ xml: '' }));
vi.mock('bpmn-js/lib/Modeler', () => {
  // Every service the editor asks for accepts any call.
  const service: any = new Proxy(() => service, { get: () => service });
  return {
    default: class {
      on() {}

      off() {}

      get() {
        return service;
      }

      importXML() {
        return Promise.resolve({ warnings: [] });
      }

      saveXML() {
        return Promise.resolve({ xml: saved.xml });
      }

      destroy() {}
    },
  };
});

// These modules load bpmn-js internals that Node cannot resolve; the test needs none of them.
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
vi.mock('bpmn-js/lib/Viewer', () => ({ default: class {} }));
const dmn = vi.hoisted(() => ({
  open: vi.fn<() => Promise<{ warnings: string[] }>>(),
  save: vi.fn<() => Promise<{ xml: string }>>(),
}));
vi.mock('dmn-js/lib/Modeler', () => ({
  default: class {
    on() {}

    off() {}

    destroy() {}

    getActiveViewer() {
      return null;
    }

    getDefinitions() {
      return { drgElement: [] };
    }

    importXML = dmn.open;

    saveXML = dmn.save;
  },
}));
const can = vi.hoisted(() => vi.fn((_action: string) => true));
const ability = { can };
vi.mock('../hooks/PermissionService', () => ({
  usePermissionFetcher: () => ({ ability }),
}));

const source = (result: string) =>
  `<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"
    xmlns:s="http://spiffworkflow.org/bpmn/schema/1.0/core" targetNamespace="urn:exchange">
    <process id="P"><businessRuleTask id="Choose"><extensionElements>
      <s:calledDecisionId>scoring</s:calledDecisionId>${result}
    </extensionElements></businessRuleTask></process>
  </definitions>`;

describe('BpmnEditor serialization', () => {
  it('checks the modeler output against the opened diagram', async () => {
    const xml = source('<s:resultVariable>score</s:resultVariable>');
    const ref = createRef<BpmnEditorRef>();
    render(
      <BpmnEditor
        ref={ref}
        diagramType="bpmn"
        diagramXML={xml}
        modifiedProcessModelId="model"
        apiService={{} as any}
      />,
    );

    saved.xml = xml;
    await waitFor(async () => expect(await ref.current?.getXML()).toBe(xml));
    saved.xml = source(
      '<s:resultVariable>score</s:resultVariable><s:resultVariable>score</s:resultVariable>',
    );
    await expect(ref.current?.getXML()).rejects.toThrow(
      /Choose.*resultVariable/,
    );
  });
});

describe('DMN source protection', () => {
  afterEach(() => {
    can.mockImplementation(() => true);
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  const file = readFileSync(
    'test/dmn-interchange/constrained-type.dmn',
    'utf8',
  );
  const lost = file.replace(/<typeConstraint.*<\/typeConstraint>/, '');
  const button = () => screen.getByRole('button', { name: 'Save' });
  const editor = (
    saveDiagram: (xml: string) => void,
    fileName = 'type.dmn',
  ) => (
    <ReactDiagramEditor
      modifiedProcessModelId="model"
      fileName={fileName}
      diagramType="dmn"
      diagramXML={file}
      saveDiagram={saveDiagram}
    />
  );
  const expectSourceOnly = async (expected = file) => {
    const originalSource = await screen.findByLabelText('Original DMN source');
    expect(originalSource).toHaveValue(expected);
    expect(originalSource).toHaveProperty('readOnly', true);
    expect(button()).toBeDisabled();
    fireEvent.click(button());
  };
  it('requires a clean import and a lossless first export before enabling Save', async () => {
    const saveDiagram = vi.fn();
    const ready = Promise.withResolvers<{ warnings: string[] }>();
    dmn.open.mockReturnValueOnce(ready.promise);
    dmn.save.mockResolvedValueOnce({ xml: lost });
    const { rerender } = render(editor(saveDiagram), { wrapper: MemoryRouter });
    expect(button()).toBeDisabled();
    await act(async () => ready.resolve({ warnings: [] }));
    await expectSourceOnly();
    expect(saveDiagram).not.toHaveBeenCalled();

    dmn.open.mockResolvedValueOnce({ warnings: [] });
    dmn.save.mockResolvedValue({ xml: file });
    rerender(editor(saveDiagram, 'other.dmn'));
    await waitFor(() => expect(button()).toBeEnabled());
    fireEvent.click(button());
    await waitFor(() => expect(saveDiagram).toHaveBeenCalledWith(file));
  });
  it('blocks a later edit that drops a constraint', async () => {
    const saveDiagram = vi.fn();
    dmn.open.mockResolvedValueOnce({ warnings: [] });
    dmn.save
      .mockResolvedValueOnce({ xml: file })
      .mockResolvedValueOnce({ xml: lost });
    render(editor(saveDiagram), { wrapper: MemoryRouter });
    await waitFor(() => expect(button()).toBeEnabled());
    fireEvent.click(button());
    await expectSourceOnly();
    expect(saveDiagram).not.toHaveBeenCalled();
  });
  it('allows local recovery when the first DMN export loses content', async () => {
    const ref = createRef<BpmnEditorRef>();
    const status = vi.fn();
    dmn.open.mockResolvedValueOnce({ warnings: [] });
    dmn.save.mockResolvedValue({ xml: lost });
    render(
      <BpmnEditor
        ref={ref}
        diagramType="dmn"
        diagramXML={file}
        modifiedProcessModelId="model"
        apiService={{} as any}
        onDmnStatus={status}
      />,
    );
    await waitFor(() =>
      expect(status).toHaveBeenLastCalledWith({ original: file }),
    );
    expect(await ref.current?.getXML()).toBe('');
    expect(await ref.current?.getRecoveryXML()).toBe(lost);
    expect(await ref.current?.getXML()).toBe('');
  });

  it('keeps unchecked recovery separate from a refused DMN save', async () => {
    const ref = createRef<BpmnEditorRef>();
    const status = vi.fn();
    const draft = lost.replace('50', '61');
    dmn.open.mockResolvedValueOnce({ warnings: [] });
    dmn.save
      .mockResolvedValueOnce({ xml: file })
      .mockResolvedValue({ xml: draft });
    render(
      <BpmnEditor
        ref={ref}
        diagramType="dmn"
        diagramXML={file}
        modifiedProcessModelId="model"
        apiService={{} as any}
        onDmnStatus={status}
      />,
    );
    await waitFor(() => expect(status).toHaveBeenLastCalledWith('editable'));
    expect(await ref.current?.getRecoveryXML()).toBe(draft);
    expect(status).toHaveBeenLastCalledWith('editable');
    await expect(ref.current?.getXML()).rejects.toThrow(/preserve/);
    expect(status).toHaveBeenLastCalledWith({ original: file });
    expect(await ref.current?.getRecoveryXML()).toBe(draft);
    expect(await ref.current?.getXML()).toBe('');
  });

  it('drops pending DMN recovery when a different file fails to load', async () => {
    const ref = createRef<BpmnEditorRef>();
    const status = vi.fn();
    const pending = Promise.withResolvers<{ xml: string }>();
    dmn.open.mockResolvedValueOnce({ warnings: [] });
    dmn.save
      .mockResolvedValueOnce({ xml: file })
      .mockReturnValueOnce(pending.promise);
    const editorFor = (xml: string) => (
      <BpmnEditor
        ref={ref}
        diagramType="dmn"
        diagramXML={xml}
        modifiedProcessModelId="model"
        apiService={{} as any}
        onDmnStatus={status}
      />
    );
    const { rerender } = render(editorFor(file));
    await waitFor(() => expect(status).toHaveBeenLastCalledWith('editable'));
    const recovery = ref.current?.getRecoveryXML();
    rerender(editorFor('<invalid/>'));
    await waitFor(() =>
      expect(status).toHaveBeenLastCalledWith({ original: '<invalid/>' }),
    );
    pending.resolve({ xml: file });
    expect(await recovery).toBe('');
    expect(await ref.current?.getRecoveryXML()).toBe('');
  });

  it.each(['failed', 'successful'])(
    'uses the last confirmed DMN after a %s save and a refused edit',
    async (outcome) => {
      const saveDiagram = vi.fn();
      const draft = file.replace('50', '61');
      dmn.open.mockResolvedValue({ warnings: [] });
      dmn.save
        .mockResolvedValueOnce({ xml: file })
        .mockResolvedValueOnce({ xml: draft })
        .mockResolvedValueOnce({ xml: draft })
        .mockResolvedValueOnce({ xml: lost });
      const view = (diagramXML: string, confirmed = file) => (
        <ReactDiagramEditor
          modifiedProcessModelId="model"
          fileName="type.dmn"
          diagramType="dmn"
          diagramXML={diagramXML}
          savedDmnXML={confirmed}
          saveDiagram={saveDiagram}
        />
      );
      const { rerender } = render(view(file), { wrapper: MemoryRouter });
      await waitFor(() => expect(button()).toBeEnabled());
      fireEvent.click(button());
      await waitFor(() => expect(saveDiagram).toHaveBeenCalledWith(draft));
      rerender(view(draft));
      await waitFor(() => expect(button()).toBeEnabled());
      const confirmed = outcome === 'successful' ? draft : file;
      rerender(view(draft, confirmed));
      fireEvent.click(button());
      await expectSourceOnly(confirmed);
      expect(saveDiagram).toHaveBeenCalledTimes(1);
    },
  );

  it.each([true, false])(
    'gates draft download on read access (%s)',
    async (allowed) => {
      const draft = file.replace('50', '61');
      can.mockImplementation((action) => action !== 'GET' || allowed);
      dmn.open.mockResolvedValueOnce({ warnings: [] });
      dmn.save.mockResolvedValueOnce({ xml: lost });
      const saveDiagram = vi.fn();
      render(
        <ReactDiagramEditor
          modifiedProcessModelId="model"
          fileName="type.dmn"
          diagramType="dmn"
          diagramXML={draft}
          savedDmnXML={file}
          rejectedDmnXML={draft}
          saveDiagram={saveDiagram}
        />,
        { wrapper: MemoryRouter },
      );
      await expectSourceOnly();
      const recovery = screen.queryByRole('button', {
        name: 'Download unsaved draft',
      });
      if (!allowed) {
        expect(recovery).toBeNull();
        return;
      }
      const createObjectURL = vi.fn((_file: Blob) => 'blob:draft');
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
      fireEvent.click(recovery!);
      await waitFor(() => expect(click).toHaveBeenCalledOnce());
      expect(click.mock.contexts[0]).toHaveProperty(
        'download',
        'type.draft.dmn',
      );
      const reader = new FileReader();
      reader.readAsText(createObjectURL.mock.calls[0][0]);
      await waitFor(() => expect(reader.result).toBe(draft));
      expect(saveDiagram).not.toHaveBeenCalled();
      await waitFor(() =>
        expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:draft'),
      );
    },
  );

  it('does not expose the previous file during navigation or after a late response', async () => {
    const { default: ProcessModelEditDiagram } =
      await import('../views/ProcessModelEditDiagram');
    vi.stubGlobal(
      'Worker',
      class {
        terminate() {}
      },
    );
    const pending: Array<(xml: string) => void> = [];
    vi.spyOn(HttpService, 'makeCallToBackend').mockImplementation(
      ({ path, successCallback }) => {
        const id = path.split('/')[2]?.split('?')[0];
        if (path.includes('/files/')) {
          pending.push((xml) =>
            successCallback({
              name: 'a.dmn',
              process_model_id: id,
              file_contents: xml,
            }),
          );
        } else if (path.startsWith('/process-models/')) {
          successCallback({ id, display_name: id, files: [] });
        } else if (path === '/script-assist/enabled') {
          successCallback({ ok: false });
        } else {
          successCallback([]);
        }
      },
    );
    const path = (id: string) => '/process-models/' + id + '/files/a.dmn';
    render(
      <MemoryRouter initialEntries={[path('first')]}>
        <Link to={path('second')}>Second</Link>
        <Link to={path('third')}>Third</Link>
        <Routes>
          <Route
            path="/process-models/:process_model_id/files/:file_name"
            element={<ProcessModelEditDiagram />}
          />
        </Routes>
      </MemoryRouter>,
    );
    await waitFor(() => expect(pending).toHaveLength(1));
    act(() => pending[0]('<first/>'));
    await expectSourceOnly('<first/>');
    fireEvent.click(screen.getByText('Second'));
    await waitFor(() => expect(pending).toHaveLength(2));
    expect(screen.queryByLabelText('Original DMN source')).toBeNull();
    fireEvent.click(screen.getByText('Third'));
    await waitFor(() => expect(pending).toHaveLength(3));
    act(() => pending[2]('<third/>'));
    await expectSourceOnly('<third/>');
    act(() => pending[1]('<second/>'));
    await expectSourceOnly('<third/>');
  });

  it('shows the original source after a warning or a failed import', async () => {
    const saveDiagram = vi.fn();
    dmn.open
      .mockResolvedValueOnce({ warnings: ['unknown content'] })
      .mockRejectedValueOnce(new Error('import failed'));
    const { rerender } = render(editor(saveDiagram), { wrapper: MemoryRouter });
    await expectSourceOnly();
    rerender(editor(saveDiagram, 'broken.dmn'));
    await expectSourceOnly();
    expect(saveDiagram).not.toHaveBeenCalled();
  });
});

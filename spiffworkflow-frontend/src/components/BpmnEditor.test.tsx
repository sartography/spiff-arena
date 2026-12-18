import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { createRef } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { readFileSync } from 'node:fs';
import ReactDiagramEditor from './ReactDiagramEditor';
import { describe, expect, it, vi } from 'vitest';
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

    importXML = dmn.open;

    saveXML = dmn.save;
  },
}));
vi.mock('../hooks/PermissionService', () => ({
  usePermissionFetcher: () => ({ ability: { can: () => true } }),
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
  const expectSourceOnly = async () => {
    const originalSource = await screen.findByLabelText('Original DMN source');
    expect(originalSource).toHaveValue(file);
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

import { render, waitFor } from '@testing-library/react';
import { createRef } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import BpmnEditor, {
  BpmnEditorRef,
} from '../../packages/bpmn-js-spiffworkflow-react/src/components/BpmnEditor';
import { KeepVendorContentModule } from '../../packages/bpmn-js-spiffworkflow-react/src/components/dmnInterchange';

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
  options: [] as any[],
  warnings: [] as unknown[],
  exported: '',
  pending: null as Promise<unknown> | null,
}));
vi.mock('dmn-js/lib/Modeler', () => {
  const service: any = new Proxy(() => service, { get: () => service });
  return {
    default: class {
      constructor(options: unknown) {
        dmn.options.push(options);
      }

      on() {}

      off() {}

      get() {
        return service;
      }

      getActiveViewer() {
        return service;
      }

      getDefinitions() {
        return {};
      }

      async importXML() {
        await dmn.pending;
        return { warnings: dmn.warnings };
      }

      saveXML() {
        return Promise.resolve({ xml: dmn.exported });
      }

      destroy() {}
    },
  };
});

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

const dmnFile = (version: string) =>
  `<definitions xmlns="https://www.omg.org/spec/DMN/${version}/MODEL/" id="d" name="D" namespace="urn:d">
    <decision id="pick" name="Pick"><literalExpression><text>1</text></literalExpression></decision>
  </definitions>`;

describe('BpmnEditor DMN versions', () => {
  beforeEach(() => {
    dmn.options = [];
    dmn.warnings = [];
    dmn.pending = null;
  });

  function open(xml: string) {
    const ref = createRef<BpmnEditorRef>();
    const onDmnReadOnly = vi.fn();
    render(
      <BpmnEditor
        ref={ref}
        diagramType="dmn"
        diagramXML={xml}
        modifiedProcessModelId="model"
        apiService={{} as any}
        onDmnReadOnly={onDmnReadOnly}
      />,
    );
    return { ref, onDmnReadOnly };
  }

  it('builds the modeler for the file version and saves it', async () => {
    const xml = dmnFile('20240513');
    dmn.exported = xml;
    const { ref, onDmnReadOnly } = open(xml);
    await waitFor(async () => expect(await ref.current?.getXML()).toBe(xml));
    expect(dmn.options).toHaveLength(1);
    expect(dmn.options[0].moddleExtensions.dmn.uri).toBe(
      'https://www.omg.org/spec/DMN/20240513/MODEL/',
    );
    expect(dmn.options[0].decisionTable.debounceInput).toBe(false);
    expect(dmn.options[0].literalExpression.debounceInput).toBe(false);
    expect(dmn.options[0].decisionTable.additionalModules).toContain(
      KeepVendorContentModule,
    );
    expect(onDmnReadOnly).not.toHaveBeenCalled();
  });

  it.each([
    [
      'the export drops content',
      [],
      (xml: string) => xml.replace('<text>1</text>', ''),
    ],
    ['the import warns', [new Error('unknown element')], (xml: string) => xml],
  ])('is read-only when %s', async (_, warnings, exportOf) => {
    const xml = dmnFile('20230324');
    dmn.warnings = warnings;
    dmn.exported = exportOf(xml);
    const { ref, onDmnReadOnly } = open(xml);
    await waitFor(() => expect(onDmnReadOnly).toHaveBeenCalledWith(xml));
    await expect(ref.current?.getXML()).rejects.toThrow(/read-only/);
  });

  it('is read-only when the file cannot be imported', async () => {
    const xml = dmnFile('20191111');
    dmn.pending = Promise.reject(new Error('unparsable content'));
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { ref, onDmnReadOnly } = open(xml);
    await waitFor(() => expect(onDmnReadOnly).toHaveBeenCalledWith(xml));
    await expect(ref.current?.getXML()).rejects.toThrow(/read-only/);
  });

  it('saves nothing until the file has been checked', async () => {
    const xml = dmnFile('20191111');
    dmn.exported = xml;
    const imported = Promise.withResolvers();
    dmn.pending = imported.promise;
    const { ref } = open(xml);
    await waitFor(() => expect(ref.current).not.toBeNull());
    expect(await ref.current?.getXML()).toBe('');
    imported.resolve(undefined);
    await waitFor(async () => expect(await ref.current?.getXML()).toBe(xml));
  });

  it('saves nothing while a new version of the file is being checked', async () => {
    const xml = dmnFile('20191111');
    dmn.exported = xml;
    const ref = createRef<BpmnEditorRef>();
    const editor = (diagramXML: string) => (
      <BpmnEditor
        ref={ref}
        diagramType="dmn"
        diagramXML={diagramXML}
        modifiedProcessModelId="model"
        apiService={{} as any}
      />
    );
    const { rerender } = render(editor(xml));
    await waitFor(async () => expect(await ref.current?.getXML()).toBe(xml));
    const imported = Promise.withResolvers();
    dmn.pending = imported.promise;
    const next = xml.replace('<text>1</text>', '<text>2</text>');
    dmn.exported = next;
    rerender(editor(next));
    await waitFor(async () => expect(await ref.current?.getXML()).toBe(''));
    imported.resolve(undefined);
    await waitFor(async () => expect(await ref.current?.getXML()).toBe(next));
  });

  it('is read-only for a DMN 1.2 file, which dmn-js cannot import', async () => {
    const xml = dmnFile('20180521');
    dmn.pending = Promise.reject(
      new Error(
        'unsupported DMN 1.2 file detected; only DMN 1.3 files can be opened',
      ),
    );
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const { ref, onDmnReadOnly } = open(xml);
    await waitFor(() => expect(onDmnReadOnly).toHaveBeenCalledWith(xml));
    expect(dmn.options[0].moddleExtensions.dmn.uri).toBe(
      'https://www.omg.org/spec/DMN/20191111/MODEL/',
    );
    await expect(ref.current?.getXML()).rejects.toThrow(/read-only/);
  });
});

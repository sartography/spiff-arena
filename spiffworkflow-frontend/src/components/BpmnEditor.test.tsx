import { render, waitFor } from '@testing-library/react';
import { createRef } from 'react';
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
vi.mock('dmn-js/lib/Modeler', () => ({ default: class {} }));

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

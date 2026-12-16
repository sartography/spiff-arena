import spiff from 'bpmn-js-spiffworkflow/app/spiffworkflow/moddle/spiffworkflow.json';

// The published descriptor only has the service task operator attribute.
// Business Rule Tasks use a separate element with a text body.
export const spiffModdleExtension = spiff.types.some(
  (type) => type.name === 'ResultVariable',
)
  ? spiff
  : {
      ...spiff,
      types: [
        ...spiff.types,
        {
          name: 'ResultVariable',
          superClass: ['Element'],
          properties: [{ name: 'value', isBody: true, type: 'String' }],
        },
      ],
    };

const bpmn = 'http://www.omg.org/spec/BPMN/20100524/MODEL';

function decisionResults(xml: string) {
  const doc = new DOMParser().parseFromString(xml, 'application/xml');
  if (doc.querySelector('parsererror')) {
    throw new Error('Cannot check decision results. Check the XML source.');
  }
  const fields = new Map<string, string[]>();
  for (const task of Array.from(
    doc.getElementsByTagNameNS(bpmn, 'businessRuleTask'),
  )) {
    const results: string[] = [];
    for (const extension of Array.from(task.children)) {
      if (
        extension.namespaceURI !== bpmn ||
        extension.localName !== 'extensionElements'
      ) {
        continue;
      }
      for (const child of Array.from(extension.children)) {
        if (
          child.namespaceURI === spiff.uri &&
          child.localName === 'resultVariable'
        ) {
          results.push(child.textContent?.trim() ?? '');
        }
      }
    }
    fields.set(task.id, results);
  }
  return fields;
}

export function checkDecisionResults(source: string, saved: string) {
  if (!source.includes('resultVariable')) {
    return;
  }
  // Check the source XML because moddle can discard an extension during import.
  const current = decisionResults(saved);
  for (const [id, fields] of decisionResults(source)) {
    const after = current.get(id);
    if (!fields.length || !after) {
      continue;
    }
    if (
      fields.length !== 1 ||
      !fields[0] ||
      after.length !== 1 ||
      after[0] !== fields[0]
    ) {
      throw new Error(
        `Cannot save Business Rule Task ${id}. Check resultVariable in the BPMN source.`,
      );
    }
  }
}

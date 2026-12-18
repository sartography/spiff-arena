import dmn from 'dmn-moddle/resources/dmn/json/dmn13.json';
import dmndi from 'dmn-moddle/resources/dmn/json/dmndi13.json';

// Match Ed's DMN reader. The model and diagram namespaces change independently.
// DMN 1.5 added typeConstraint alongside allowedValues on item definitions.
const types = dmn.types.map((type) =>
  type.name !== 'ItemDefinition'
    ? type
    : {
        ...type,
        properties: type.properties?.flatMap((field) =>
          field.name === 'allowedValues'
            ? [field, { ...field, name: 'typeConstraint' }]
            : [field],
        ),
      },
);

const formats = [
  ['20191111', '20191111'], // 1.3
  ['20211108', '20191111'], // 1.4
  ['20230324', '20230324'], // 1.5
  ['20240513', '20230324'], // 1.6
].map(([model, diagram]) => ({
  dmn: {
    ...dmn,
    uri: 'https://www.omg.org/spec/DMN/' + model + '/MODEL/',
    types: model >= '20230324' ? types : dmn.types,
  },
  dmndi: {
    ...dmndi,
    uri: 'https://www.omg.org/spec/DMN/' + diagram + '/DMNDI/',
  },
}));

// New files use the 1.3 template, fetched after the modeler is created.
export const defaultDmnFormat = formats[0];

export function readDmn(xml: string) {
  const doc = new DOMParser().parseFromString(xml, 'application/xml');
  const root = doc.documentElement;
  const format = formats.find(
    (candidate) => candidate.dmn.uri === root.namespaceURI,
  );
  if (
    !format ||
    doc.doctype ||
    root.localName !== 'definitions' ||
    doc.getElementsByTagName('parsererror').length
  ) {
    return null;
  }
  return { doc, format };
}

type Source = NonNullable<ReturnType<typeof readDmn>>;

function name(node: Element | Attr) {
  return '{' + (node.namespaceURI ?? '') + '}' + node.localName;
}

// Prefixes in attribute values (e.g. typeRef="vendor:Score") and expression
// text can be the only use of a namespace. Losing that binding changes the file.
function value(owner: Element | null, text: string) {
  return [
    text,
    ...Array.from(
      text.matchAll(/([\p{L}_][\p{L}\p{N}_.-]*):[\p{L}_]/gu),
      ([, prefix]) => owner?.lookupNamespaceURI(prefix),
    ),
  ];
}

// Ignore indentation, attribute order and prefix spelling only. Keep ordered
// children, comments, processing instructions, extension data and text values.
function content(node: Node): unknown {
  if (
    node.nodeType !== Node.ELEMENT_NODE &&
    node.nodeType !== Node.DOCUMENT_NODE
  ) {
    return [
      node.nodeType,
      node.nodeName,
      value(node.parentElement, node.nodeValue ?? ''),
    ];
  }
  const element = node as Element;
  const attrs = Array.from(element.attributes ?? [])
    .filter((attr) => attr.namespaceURI !== 'http://www.w3.org/2000/xmlns/')
    .map((attr) => [name(attr), value(element, attr.value)] as const)
    .sort(([a], [b]) => a.localeCompare(b));
  const children = Array.from(node.childNodes);
  const mixed = children.some(
    (child) => child.nodeType === Node.TEXT_NODE && child.nodeValue?.trim(),
  );
  const meaningful = children.filter(
    (child) =>
      child.nodeType !== Node.TEXT_NODE ||
      mixed ||
      !element.children.length ||
      element.closest?.('[xml\\:space="preserve"]'),
  );
  return [
    element.localName ? name(element) : '#document',
    attrs,
    meaningful.map(content),
  ];
}

const boxed = new Set([
  'context',
  'list',
  'relation',
  'invocation',
  'functionDefinition',
  'conditional',
  'iterator',
  'for',
  'some',
  'every',
  'filter',
]);

// Compare content outside the editing controls again after a user edit.
function protectedContent({ doc, format }: Source) {
  const protectedNodes = Array.from(
    doc.getElementsByTagNameNS(format.dmn.uri, '*'),
  )
    .filter(
      (node) =>
        [
          'itemDefinition',
          'extensionElements',
          'annotation',
          'annotationEntry',
        ].includes(node.localName) ||
        (node.parentElement?.localName === 'decision' &&
          boxed.has(node.localName)),
    )
    .map((node) => [node.parentElement?.getAttribute('id'), content(node)]);
  // Only the first diagram is editable in the DRD view.
  const pages = Array.from(
    doc.getElementsByTagNameNS(format.dmndi.uri, 'DMNDiagram'),
  );
  return JSON.stringify([protectedNodes, pages.slice(1).map(content)]);
}

// Identify anonymous bounds and waypoints by their position under a stable ID.
function address(node: Element): string {
  const parent = node.parentElement;
  if (!parent || node.hasAttribute('id')) {
    return JSON.stringify([name(node), node.getAttribute('id')]);
  }
  const peers = Array.from(parent.children).filter(
    (other) => name(other) === name(node),
  );
  return address(parent) + '/' + name(node) + '[' + peers.indexOf(node) + ']';
}

const decimal = (v: string) => v.replace(/(\.\d*?[1-9])0+$|\.0+$/, '$1');

// dmn-js omits the explicit default and strips trailing decimal zeroes.
// Restore only equivalent values, never overwrite an actual diagram move.
function spellings({ doc, format }: Source) {
  const geometry = new Set([
    '{http://www.omg.org/spec/DMN/20180521/DC/}Bounds',
    '{http://www.omg.org/spec/DMN/20180521/DI/}waypoint',
    '{' + format.dmndi.uri + '}Size',
  ]);
  const fields = new Map<string, Attr[]>();
  for (const node of doc.getElementsByTagName('*')) {
    const coords = geometry.has(name(node));
    const table =
      node.namespaceURI === format.dmn.uri &&
      node.localName === 'decisionTable';
    if (!coords && !table) continue;
    const attrs = Array.from(node.attributes).filter((attr) =>
      table
        ? attr.name === 'hitPolicy' && attr.value === 'UNIQUE'
        : ['x', 'y', 'width', 'height'].includes(attr.name) &&
          decimal(attr.value) !== attr.value,
    );
    if (attrs.length) fields.set(address(node), attrs);
  }
  return (saved: Document) => {
    if (!fields.size) return false;
    let changed = false;
    for (const node of saved.getElementsByTagName('*')) {
      if (!geometry.has(name(node)) && node.localName !== 'decisionTable') {
        continue;
      }
      for (const attr of fields.get(address(node)) ?? []) {
        const current = node.getAttribute(attr.name);
        if (
          attr.name === 'hitPolicy'
            ? current === null
            : current !== null &&
              current !== attr.value &&
              decimal(current) === decimal(attr.value)
        ) {
          node.setAttribute(attr.name, attr.value);
          changed = true;
        }
      }
    }
    return changed;
  };
}

export function checkDmnRoundTrip(source: Source, projection: string) {
  const restore = spellings(source);
  const protectedXml = protectedContent(source);

  function check(xml: string, initial: boolean) {
    const result = readDmn(xml);
    if (!result || result.format !== source.format) {
      throw new Error('The DMN version changed.');
    }
    const changed = restore(result.doc);
    const preserved = initial
      ? JSON.stringify(content(result.doc)) ===
        JSON.stringify(content(source.doc))
      : protectedContent(result) === protectedXml;
    if (!preserved) {
      throw new Error(
        'The diagram cannot preserve all of the original DMN content.',
      );
    }
    return changed ? new XMLSerializer().serializeToString(result.doc) : xml;
  }

  check(projection, true);
  return (xml: string) => check(xml, false);
}

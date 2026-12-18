import dmn from 'dmn-moddle/resources/dmn/json/dmn13.json';
import dmndi from 'dmn-moddle/resources/dmn/json/dmndi13.json';

// dmn-js only reads DMN 1.3. Later versions keep the 1.3 elements Arena edits,
// so read and write them with the 1.3 schema under their own namespaces.
// The model and diagram namespaces change independently.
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
    uri: `https://www.omg.org/spec/DMN/${model}/MODEL/`,
    types: model >= '20230324' ? types : dmn.types,
  },
  dmndi: {
    ...dmndi,
    uri: `https://www.omg.org/spec/DMN/${diagram}/DMNDI/`,
  },
}));

export type DmnFormat = (typeof formats)[number];

// For new files. dmn-js cannot open DMN 1.1 and 1.2 files, so they are read-only.
export const defaultDmnFormat = formats[0];

// Pass as moddleExtensions so dmn-js reads and writes the file's own version.
export function dmnFormat(xml: string): DmnFormat | null {
  const root = new DOMParser().parseFromString(
    xml,
    'application/xml',
  ).documentElement;
  return (
    formats.find((candidate) => candidate.dmn.uri === root.namespaceURI) ?? null
  );
}

const XMLNS = 'http://www.w3.org/2000/xmlns/';
const COORDINATES = ['x', 'y', 'width', 'height'];
const decimal = (v: string) => v.replace(/(\.\d*?[1-9])0+$|\.0+$/, '$1');

function name(node: Element | Attr) {
  return `{${node.namespaceURI ?? ''}}${node.localName}`;
}

// A prefix in an attribute value (e.g. typeRef="vendor:Score") can be the only
// use of a namespace, so compare the namespace it resolves to.
function value(owner: Element | null, text: string) {
  return [
    text,
    ...Array.from(
      text.matchAll(/([\p{L}_][\p{L}\p{N}_.-]*):[\p{L}_]/gu),
      ([, prefix]) => owner?.lookupNamespaceURI(prefix),
    ),
  ];
}

// The content of a node, ignoring indentation, attribute order, prefix
// spelling, and two things dmn-js writes differently with the same meaning:
// it omits hitPolicy="UNIQUE" (the default) and trailing decimal zeroes.
function content(node: Node): unknown {
  if (node.nodeType !== Node.ELEMENT_NODE) {
    return [
      node.nodeType,
      node.nodeName,
      value(node.parentElement, node.nodeValue ?? ''),
    ];
  }
  const element = node as Element;
  const attrs = Array.from(element.attributes)
    .filter((attr) => attr.namespaceURI !== XMLNS)
    .map((attr) => {
      const text = COORDINATES.includes(attr.name)
        ? decimal(attr.value)
        : attr.value;
      return [name(attr), value(element, text)] as const;
    })
    .filter(
      ([attr, [text]]) =>
        !(
          element.localName === 'decisionTable' &&
          attr === '{}hitPolicy' &&
          text === 'UNIQUE'
        ),
    )
    .sort(([a], [b]) => a.localeCompare(b));
  const children = Array.from(element.childNodes);
  const mixed = children.some(
    (child) => child.nodeType === Node.TEXT_NODE && child.nodeValue?.trim(),
  );
  return [
    name(element),
    attrs,
    children
      .filter(
        (child) =>
          child.nodeType !== Node.TEXT_NODE ||
          mixed ||
          !element.children.length,
      )
      .map(content),
  ];
}

// True if dmn-js wrote back everything in the file it read. dmn-js drops
// content it does not model (comments, DMN 1.4+ boxed expressions, unknown
// attributes) without always warning, so Arena edits a file only when its
// first export keeps all of it. dmn-js keeps what it read, so a file that
// passes keeps that content through later edits (see DmnInterchange.test.ts).
export function dmnRoundTrips(original: string, exported: string) {
  const parse = (xml: string) =>
    new DOMParser().parseFromString(xml, 'application/xml');
  const before = parse(original);
  const after = parse(exported);
  if (
    before.getElementsByTagName('parsererror').length ||
    after.getElementsByTagName('parsererror').length
  ) {
    return false;
  }
  // Compare the whole document: comments can sit outside the root.
  const all = (doc: Document) =>
    JSON.stringify(Array.from(doc.childNodes, content));
  return all(before) === all(after);
}

type ModdleObject = {
  $descriptor?: { isGeneric?: boolean; properties?: unknown[] };
  [key: string]: unknown;
};

// dmn-js reads vendor extensions as generic elements whose descriptor has no
// property list, and deleting a rule that holds one walks that list and
// throws. Give each such descriptor an empty list after import.
export function allowGenericExtensions(definitions: ModdleObject) {
  const seen = new Set<object>();
  const visit = (node: unknown) => {
    if (!node || typeof node !== 'object' || seen.has(node)) return;
    seen.add(node);
    if (Array.isArray(node)) {
      node.forEach(visit);
      return;
    }
    const element = node as ModdleObject;
    if (element.$descriptor?.isGeneric) element.$descriptor.properties ??= [];
    Object.keys(element)
      .filter((key) => !key.startsWith('$'))
      .forEach((key) => visit(element[key]));
  };
  visit(definitions);
}

// True if an object or anything inside it holds vendor content: an extension
// that dmn-js reads as a generic element, or an attribute from another namespace.
function holdsVendorContent(root: unknown) {
  const seen = new Set<object>();
  const visit = (node: unknown): boolean => {
    if (!node || typeof node !== 'object' || seen.has(node)) return false;
    seen.add(node);
    if (Array.isArray(node)) return node.some(visit);
    const element = node as ModdleObject;
    const attrs = Object.keys((element.$attrs as object | undefined) ?? {});
    return (
      Boolean(element.$descriptor?.isGeneric) ||
      attrs.some((attr) => attr !== 'xmlns' && !attr.startsWith('xmlns:')) ||
      Object.keys(element)
        .filter((key) => !key.startsWith('$'))
        .some((key) => visit(element[key]))
    );
  };
  return visit(root);
}

type TableElement = {
  businessObject?: unknown;
  cells?: { businessObject?: unknown }[];
};
type Clipboard = Record<'copy' | 'cut', (elements: unknown) => void>;

// dmn-js's clipboard drops vendor attributes and cannot paste vendor
// extensions, so a cut row or column would lose them. Copy and cut do nothing
// for a row or column that holds any. Add to the decision table's modules.
class KeepVendorContent {
  static $inject = ['copyCutPaste'];

  constructor(clipboard: Clipboard) {
    (['copy', 'cut'] as const).forEach((action) => {
      const run = clipboard[action].bind(clipboard);
      // eslint-disable-next-line no-param-reassign -- wraps the dmn-js service
      clipboard[action] = (elements) => {
        const list = (
          Array.isArray(elements) ? elements : [elements]
        ) as TableElement[];
        const vendor = list.some((element) =>
          holdsVendorContent([
            element?.businessObject,
            ...(element?.cells ?? []).map((cell) => cell.businessObject),
          ]),
        );
        if (!vendor) run(elements);
      };
    });
  }
}

export const KeepVendorContentModule = {
  __init__: ['keepVendorContent'],
  keepVendorContent: ['type', KeepVendorContent],
};

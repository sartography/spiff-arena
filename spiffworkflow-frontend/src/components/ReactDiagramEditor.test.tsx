import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ReactDiagramEditor from './ReactDiagramEditor';

vi.mock('../hooks/PermissionService', () => ({
  usePermissionFetcher: () => ({ ability: { can: () => true } }),
}));

const getXML = vi.fn<() => Promise<string>>();
vi.mock(
  '../../packages/bpmn-js-spiffworkflow-react/src/components/BpmnEditor',
  async () => {
    const { forwardRef, useImperativeHandle } = await import('react');
    return {
      default: forwardRef(function BpmnEditor(_props, ref) {
        useImperativeHandle(ref, () => ({ getXML }));
        return null;
      }),
    };
  },
);

const saveDiagram = vi.fn();
const props = {
  modifiedProcessModelId: 'model',
  fileName: 'a.bpmn',
  diagramType: 'bpmn',
  saveDiagram,
};
const save = () =>
  fireEvent.click(screen.getByRole('button', { name: 'Save' }));

describe('diagram serialization errors', () => {
  beforeEach(() => {
    getXML.mockReset();
    saveDiagram.mockReset();
  });

  it.each([
    { fileName: 'b.bpmn' },
    { modifiedProcessModelId: 'other' },
    { diagramType: 'dmn' },
  ])('clears a save error when switching to %o', async (change) => {
    getXML.mockRejectedValueOnce(new Error('Cannot save A'));
    const { rerender } = render(<ReactDiagramEditor {...props} />, {
      wrapper: MemoryRouter,
    });
    save();
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot save A');
    expect(saveDiagram).not.toHaveBeenCalled();

    rerender(<ReactDiagramEditor {...props} {...change} />);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('ignores a late save error after reopening the same file', async () => {
    const pending = Promise.withResolvers<string>();
    getXML.mockReturnValueOnce(pending.promise);
    const { rerender } = render(<ReactDiagramEditor {...props} />, {
      wrapper: MemoryRouter,
    });
    save();
    expect(getXML).toHaveBeenCalledOnce();
    rerender(<ReactDiagramEditor {...props} fileName="b.bpmn" />);
    rerender(<ReactDiagramEditor {...props} />);

    await act(async () => pending.reject(new Error('Cannot save A')));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(saveDiagram).not.toHaveBeenCalled();
  });

  it('keeps the current file’s error until the user retries', async () => {
    const pending = Promise.withResolvers<string>();
    getXML.mockReturnValueOnce(pending.promise);
    const { rerender } = render(<ReactDiagramEditor {...props} />, {
      wrapper: MemoryRouter,
    });
    save();
    rerender(<ReactDiagramEditor {...props} fileName="b.bpmn" />);
    getXML.mockRejectedValueOnce(new Error('Cannot save B'));
    save();
    expect(await screen.findByRole('alert')).toHaveTextContent('Cannot save B');
    await act(async () => pending.reject(new Error('Cannot save A')));
    expect(screen.getByRole('alert')).toHaveTextContent('Cannot save B');

    getXML.mockResolvedValueOnce('<xml/>');
    save();
    await waitFor(() => expect(saveDiagram).toHaveBeenCalledWith('<xml/>'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});

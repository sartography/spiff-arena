import {
  createContext,
  isValidElement,
  ReactElement,
  useMemo,
  useRef,
  useState,
} from 'react';
import { ErrorForDisplay } from '../interfaces';

type Recovery = { id: number; error: ErrorForDisplay; action: ReactElement };

type ErrorContextType = {
  recoveries?: Recovery[];
  error: null | ErrorForDisplay;
  addError: (
    error: ErrorForDisplay | null,
    recoveryAction?: ReactElement,
  ) => void;
  removeError: (recovery?: Recovery) => void;
};
export const APIErrorContext = createContext<ErrorContextType>({
  error: null,

  addError: () => {},
  removeError: () => {},
});

// @ts-ignore
// eslint-disable-next-line react/prop-types
export default function APIErrorProvider({ children }) {
  const [error, setError] = useState<ErrorForDisplay | null>(null);
  // Navigation and other requests clear the ordinary error. Only an explicit
  // dismissal should discard the submitted bytes of a rejected edit.
  const [recoveries, setRecoveries] = useState<Recovery[]>([]);
  const nextId = useRef(0);
  const contextValue = useMemo(
    () => ({
      error,
      recoveries,
      addError: (newError: ErrorForDisplay | null, action?: ReactElement) => {
        if (newError && isValidElement(action)) {
          const item = { id: nextId.current++, error: newError, action };
          setRecoveries((items) => [...items, item]);
        } else {
          setError(newError);
        }
      },
      removeError: (recovery?: Recovery) => {
        if (recovery) {
          setRecoveries((items) => items.filter((item) => item !== recovery));
        } else {
          setError(null);
        }
      },
    }),
    [error, recoveries],
  );

  return (
    <APIErrorContext.Provider value={contextValue}>
      {children}
    </APIErrorContext.Provider>
  );
}

// src/common/hooks/useAPIError/index.js
import { useContext } from 'react';
// Import MUI components if needed
// import { SomeMUIComponent } from '@mui/material';
import { APIErrorContext } from '../contexts/APIErrorContext';

function useAPIError() {
  return useContext(APIErrorContext);
}

export default useAPIError;

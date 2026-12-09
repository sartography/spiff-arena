import { useNavigate } from 'react-router-dom';
import { modifyProcessIdentifierForPathParam } from '../helpers';
import { ProcessInstance, ProcessInstanceId } from '../interfaces';
import HttpService from '../services/HttpService';

type OwnProps = {
  processInstanceId: ProcessInstanceId;
  suffix?: string;
};
export default function useProcessInstanceNavigate() {
  const navigate = useNavigate();

  const handleProcessInstanceNavigation = (
    result: any,
    suffix: string | undefined,
  ) => {
    const processInstanceResult: ProcessInstance = result.process_instance;
    let path = '/process-instances';
    if (result.uri_type === 'for-me') {
      path += '/for-me';
    }
    path += `/${modifyProcessIdentifierForPathParam(
      processInstanceResult.process_model_identifier,
    )}/${processInstanceResult.id}`;
    if (suffix !== undefined) {
      path += suffix;
    }
    const queryParams = window.location.search;
    path += queryParams;
    navigate(path);
  };

  const navigateToInstance = ({ processInstanceId, suffix }: OwnProps) => {
    HttpService.makeCallToBackend({
      path: `/process-instances/find-by-id/${processInstanceId}`,
      successCallback: (result: any) =>
        handleProcessInstanceNavigation(result, suffix),
    });
  };

  return { navigateToInstance };
}

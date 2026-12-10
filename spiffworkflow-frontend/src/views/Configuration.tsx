import { useEffect, useState } from 'react';
import { Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Tabs, Tab } from '@mui/material'; // Use MUI Tabs and Tab
import { Can } from '../contexts/Can';
import SecretList from './SecretList';
import SecretNew from './SecretNew';
import SecretShow from './SecretShow';
import AuthenticationList from './AuthenticationList';
import ProcessModelScheduleList from './ProcessModelScheduleList';
import { useUriListForPermissions } from '../hooks/UriListForPermissions';
import { PermissionsToCheck } from '../interfaces';
import { usePermissionFetcher } from '../hooks/PermissionService';
import { setPageTitle } from '../helpers';
import { UiSchemaUxElement } from '../extension_ui_schema_interfaces';
import ExtensionUxElementForDisplay from '../components/ExtensionUxElementForDisplay';
import Extension from './Extension';

type OwnProps = {
  extensionUxElements?: UiSchemaUxElement[] | null;
};

export default function Configuration({ extensionUxElements }: OwnProps) {
  const location = useLocation();
  const [selectedTabIndex, setSelectedTabIndex] = useState<number>(0);
  const navigate = useNavigate();
  const { t } = useTranslation();

  const { targetUris } = useUriListForPermissions();
  const permissionRequestData: PermissionsToCheck = {
    [targetUris.authenticationListPath]: ['GET'],
    [targetUris.secretListPath]: ['GET'],
    [targetUris.processModelScheduleListPath]: ['GET'],
  };
  const { ability, permissionsLoaded } = usePermissionFetcher(
    permissionRequestData,
  );

  useEffect(() => {
    setPageTitle([t('configuration')]);
    let newSelectedTabIndex = 0;
    if (
      location.pathname.match(/^\/(newui\/)?configuration\/authentications\b/)
    ) {
      newSelectedTabIndex = 1;
    } else if (
      location.pathname.match(/^\/(newui\/)?configuration\/schedules\b/)
    ) {
      newSelectedTabIndex = 2;
    }
    setSelectedTabIndex(newSelectedTabIndex);
  }, [location, t]);

  const configurationExtensionTab = (
    uxElement: UiSchemaUxElement,
    uxElementIndex: number,
  ) => {
    const navItemPage = `/configuration/extension${uxElement.page}`;

    let pagesToCheck = [uxElement.page];
    if (
      uxElement.location_specific_configs &&
      uxElement.location_specific_configs.highlight_on_tabs
    ) {
      pagesToCheck = uxElement.location_specific_configs.highlight_on_tabs;
    }

    pagesToCheck.forEach((pageToCheck: string) => {
      const pageToCheckNavItem = `/configuration/extension${pageToCheck}`;
      if (pageToCheckNavItem === location.pathname) {
        setSelectedTabIndex(uxElementIndex + 3);
      }
    });
    return (
      <Tab label={uxElement.label} onClick={() => navigate(navItemPage)} />
    );
  };

  // Avoid rendering incomplete tabs while permissions are still loading.
  if (!permissionsLoaded) {
    return null;
  }

  return (
    <>
      <Tabs
        value={selectedTabIndex}
        onChange={(_, newValue) => setSelectedTabIndex(newValue)}
      >
        <Can I="GET" a={targetUris.secretListPath} ability={ability}>
          <Tab
            label={t('secrets')}
            onClick={() => navigate('/configuration/secrets')}
          />
        </Can>
        <Can I="GET" a={targetUris.authenticationListPath} ability={ability}>
          <Tab
            label={t('authentications')}
            onClick={() => navigate('/configuration/authentications')}
          />
        </Can>
        <Can
          I="GET"
          a={targetUris.processModelScheduleListPath}
          ability={ability}
        >
          <Tab
            label={t('schedules')}
            onClick={() => navigate('/configuration/schedules')}
          />
        </Can>
        <ExtensionUxElementForDisplay
          displayLocation="configuration_tab_item"
          elementCallback={configurationExtensionTab}
          extensionUxElements={extensionUxElements}
        />
      </Tabs>
      <br />
      <Routes>
        <Route path="/" element={<SecretList />} />
        <Route path="secrets" element={<SecretList />} />
        <Route path="secrets/new" element={<SecretNew />} />
        <Route path="secrets/:secret_identifier" element={<SecretShow />} />
        <Route path="authentications" element={<AuthenticationList />} />
        <Route path="schedules" element={<ProcessModelScheduleList />} />
        <Route
          path="extension/:page_identifier"
          element={<Extension displayErrors={false} />}
        />
        ;
      </Routes>
    </>
  );
}

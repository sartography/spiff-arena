import { useEffect } from 'react';
import { Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Tabs, Tab } from '@mui/material'; // Use MUI Tabs and Tab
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
import { extensionUxElementMap } from '../components/ExtensionUxElementForDisplay';
import Extension from './Extension';

type OwnProps = {
  extensionUxElements?: UiSchemaUxElement[] | null;
};

export default function Configuration({ extensionUxElements }: OwnProps) {
  const location = useLocation();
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
  }, [t]);

  // Tabs are identified by value, not position: which tabs show depends on the user's permissions.
  // The selected tab comes from the URL; an extension's tab marks itself selected below.
  let selectedTab: string | false = 'secrets';
  if (location.pathname.match(/^\/(newui\/)?configuration\/extension/)) {
    selectedTab = false;
  } else if (
    location.pathname.match(/^\/(newui\/)?configuration\/authentications\b/)
  ) {
    selectedTab = 'authentications';
  } else if (
    location.pathname.match(/^\/(newui\/)?configuration\/schedules\b/)
  ) {
    selectedTab = 'schedules';
  }

  const configurationExtensionTab = (
    uxElement: UiSchemaUxElement,
    uxElementIndex: number,
  ) => {
    const navItemPage = `/configuration/extension${uxElement.page}`;
    const tabValue = `extension-${uxElementIndex}`;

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
        selectedTab = tabValue;
      }
    });
    return (
      <Tab
        key={tabValue}
        label={uxElement.label}
        value={tabValue}
        onClick={() => navigate(navItemPage)}
      />
    );
  };

  // Avoid rendering incomplete tabs while permissions are still loading.
  if (!permissionsLoaded) {
    return null;
  }

  // Built before choosing the selected tab, since an extension's tab may select itself.
  const extensionTabs = extensionUxElementMap({
    displayLocation: 'configuration_tab_item',
    elementCallback: configurationExtensionTab,
    extensionUxElements,
  });

  // A tab the user cannot see is not selected.
  const builtInTabUris: Record<string, string> = {
    secrets: targetUris.secretListPath,
    authentications: targetUris.authenticationListPath,
    schedules: targetUris.processModelScheduleListPath,
  };
  const visibleSelectedTab =
    selectedTab !== false &&
    selectedTab in builtInTabUris &&
    !ability.can('GET', builtInTabUris[selectedTab])
      ? false
      : selectedTab;

  return (
    <>
      <Tabs value={visibleSelectedTab}>
        {/* Tabs must be direct children of Tabs, which marks the selected one by cloning its children. */}
        {ability.can('GET', targetUris.secretListPath) && (
          <Tab
            label={t('secrets')}
            value="secrets"
            onClick={() => navigate('/configuration/secrets')}
          />
        )}
        {ability.can('GET', targetUris.authenticationListPath) && (
          <Tab
            label={t('authentications')}
            value="authentications"
            onClick={() => navigate('/configuration/authentications')}
          />
        )}
        {ability.can('GET', targetUris.processModelScheduleListPath) && (
          <Tab
            label={t('schedules')}
            value="schedules"
            onClick={() => navigate('/configuration/schedules')}
          />
        )}
        {extensionTabs}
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

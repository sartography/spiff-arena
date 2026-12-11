import { useEffect } from 'react';
import {
  Navigate,
  Route,
  Routes,
  useLocation,
  useNavigate,
} from 'react-router-dom';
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
import Extension from './Extension';

type OwnProps = {
  extensionUxElements?: UiSchemaUxElement[] | null;
};

type ConfigurationTab = {
  // Identifies the tab: Tabs selects by value, not position, since which tabs show depends on permissions.
  value: string;
  label: string;
  // Where the tab navigates to.
  path: string;
  // The tab is selected on any of these pages.
  pathsToHighlight: string[];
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

  // Avoid rendering incomplete tabs while permissions are still loading.
  if (!permissionsLoaded) {
    return null;
  }

  // Every tab is listed here once. A built-in tab shows if the user may read its list.
  const builtInTabs: (ConfigurationTab & { uri: string })[] = [
    {
      value: 'secrets',
      label: t('secrets'),
      path: '/configuration/secrets',
      pathsToHighlight: ['/configuration/secrets'],
      uri: targetUris.secretListPath,
    },
    {
      value: 'authentications',
      label: t('authentications'),
      path: '/configuration/authentications',
      pathsToHighlight: ['/configuration/authentications'],
      uri: targetUris.authenticationListPath,
    },
    {
      value: 'schedules',
      label: t('schedules'),
      path: '/configuration/schedules',
      pathsToHighlight: ['/configuration/schedules'],
      uri: targetUris.processModelScheduleListPath,
    },
  ];
  const extensionTabs: ConfigurationTab[] = (extensionUxElements || [])
    .filter(
      (uxElement: UiSchemaUxElement) =>
        uxElement.display_location === 'configuration_tab_item',
    )
    .map((uxElement: UiSchemaUxElement, index: number) => {
      const pages = uxElement.location_specific_configs?.highlight_on_tabs || [
        uxElement.page,
      ];
      return {
        value: `extension-${index}`,
        label: uxElement.label || '',
        path: `/configuration/extension${uxElement.page}`,
        // Extension pages are matched exactly.
        pathsToHighlight: pages.map(
          (page) => `/configuration/extension${page}`,
        ),
      };
    });
  const tabs: ConfigurationTab[] = [
    ...builtInTabs.filter((tab) => ability.can('GET', tab.uri)),
    ...extensionTabs,
  ];

  const pathname = location.pathname.replace(/\/$/, '');
  const isOnPath = (tab: ConfigurationTab, path: string) =>
    tab.value.startsWith('extension-')
      ? pathname === path
      : pathname === path || pathname.startsWith(`${path}/`);
  const selectedTab = tabs.find((tab) =>
    tab.pathsToHighlight.some((path) => isOnPath(tab, path)),
  );

  return (
    <>
      <Tabs value={selectedTab ? selectedTab.value : false}>
        {/* Tabs must be direct children of Tabs, which marks the selected one by cloning its children. */}
        {tabs.map((tab) => (
          <Tab
            key={tab.value}
            label={tab.label}
            value={tab.value}
            onClick={() => navigate(tab.path)}
          />
        ))}
      </Tabs>
      <br />
      <Routes>
        {/* Open the first tab the user can see: not everyone who can see Configuration can read secrets. */}
        <Route
          path="/"
          element={
            tabs.length > 0 ? <Navigate to={tabs[0].path} replace /> : null
          }
        />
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

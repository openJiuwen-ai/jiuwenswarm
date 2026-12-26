import { createRoot } from 'react-dom/client';
import '../../src/i18n';
import '../../src/styles/foundation.css';
import '../../src/styles/themes/default/light.css';
import '../../src/index.css';
import { ConfirmDialog as MarketConfirm } from '../../src/components/ConnectorMarket/ConfirmDialog';
import { ConfirmDialog as CommonConfirm } from '../../src/components/common/ConfirmDialog';
import CronConfirm from '../../src/components/CronPanel/ConfirmDialog';
import { CliAuthModal } from '../../src/components/ConnectorMarket/CliAuthModal';
import { ConnectTokenModal } from '../../src/components/ConnectorMarket/ConnectTokenModal';
import { UploadFileCreateModal } from '../../src/components/ConnectorMarket/UploadFileCreateModal';
import CronTaskDrawer from '../../src/components/CronPanel/CronTaskDrawer';
import { useConnectorStore } from '../../src/stores/connectorStore';

// The authentication panel may request status as soon as it opens.
useConnectorStore.setState({ waitAuth: async () => null });
const noop = () => {};
const confirm = { title: '版本切换', message: '确认切换版本？', onCancel: noop, onConfirm: noop };
const panels = {
  market: <MarketConfirm {...confirm} />,
  common: <CommonConfirm {...confirm} />,
  cron: <CronConfirm {...confirm} />,
  cli: <CliAuthModal name="demo" initial={{ type: 'auth_required' }} onCancel={noop} onConnected={noop} />,
  token: <ConnectTokenModal name="demo" displayName="Demo" response={{ type: 'credentials_required' }}
    onCancel={noop} onConnected={noop} />,
  upload: <UploadFileCreateModal onConfirm={noop} onCancel={noop} />,
  drawer: <CronTaskDrawer mode="create" projects={[]} targetOptions={[]} onClose={noop} onSubmit={noop} />,
};

const panel = new URLSearchParams(location.search).get('panel') as keyof typeof panels;
createRoot(document.getElementById('root')!).render(panels[panel]);

import { createRoot } from 'react-dom/client';
import '../../src/i18n';
import '../../src/styles/foundation.css';
import '../../src/styles/themes/default/light.css';
import '../../src/index.css';
import '../../src/components/ChatPanel/ChatPanel.css';
import '../../src/components/ChatPanel/McpAppView.css';
import '../../src/components/MarkdownRenderer/MarkdownRenderer.css';
import '../../src/features/groupChat/groupChat.css';
import '../../src/features/designer/components/DesignerPage.css';
import { ConfirmDialog as MarketConfirm } from '../../src/components/ConnectorMarket/ConfirmDialog';
import { ConfirmDialog as CommonConfirm } from '../../src/components/common/ConfirmDialog';
import CronConfirm from '../../src/components/CronPanel/ConfirmDialog';
import { CliAuthModal } from '../../src/components/ConnectorMarket/CliAuthModal';
import { ConnectTokenModal } from '../../src/components/ConnectorMarket/ConnectTokenModal';
import { UploadFileCreateModal } from '../../src/components/ConnectorMarket/UploadFileCreateModal';
import CronTaskDrawer from '../../src/components/CronPanel/CronTaskDrawer';
import { AgentDetailModal } from '../../src/components/teamArea/AgentDetailModal';
import { MediaRenderer } from '../../src/components/ChatPanel/MediaRenderer';
import { DiagnosisRecordSelect } from '../../src/features/trajectory/diagnosis/DiagnosisRecordSelect';
import { applyAppearance } from '../../src/features/webui/appearance/applyAppearance';
import { useConnectorStore } from '../../src/stores/connectorStore';

// The authentication panel may request status as soon as it opens.
useConnectorStore.setState({ waitAuth: async () => null });
Object.assign(window, { applyAppearance });
const noop = () => {};
const files = ['a.txt', 'b.txt', 'c.txt', 'd.txt'].map((filename) => (
  { type: 'document' as const, mimeType: 'text/plain', filename, path: `/${filename}` }
));
const records = ['a', 'b'].map((diagnosis_id, index) => ({
  diagnosis_id, ordinal: index, status: 'completed' as const, created_at: '2026-12-28T00:00:00Z',
  scope_kind: 'full' as const, evaluate_artifact: false, artifact_eval_applied: false,
}));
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
  member: <AgentDetailModal agentName="demo" onClose={noop} onTabChange={noop}
    state={{
      activeKey: 'error',
      sections: [{ key: 'error', label: 'Error', icon: '', content: 'demo', accent: 'red' }],
    }} />,
  timeline: (
    <div className="chat-timeline" style={{ position: 'relative', height: 600 }}>
      <MediaRenderer items={files} />
      <div className="diagram-menu"><button className="diagram-menu__item">demo</button></div>
      <div className="mcp-app-view__approval">demo</div>
    </div>
  ),
  menus: (
    <div style={{ position: 'relative', height: 600 }}>
      <DiagnosisRecordSelect items={records} currentId="a" onSelect={noop} onDelete={noop} />
      <div className="group-chat-mention-menu">
        <button role="option" aria-selected="false">demo</button>
        <button role="option" aria-selected="true">demo</button>
      </div>
      <div className="designer-chat-panel__at-menu">
        <button>demo</button>
        <button className="is-active">demo</button>
      </div>
      <div className="chat-composer-suggestion--slash">
        <button className="chat-composer-suggestion__item">demo</button>
        <button className="chat-composer-suggestion__item chat-composer-suggestion__item--active">demo</button>
      </div>
    </div>
  ),
};

const panel = new URLSearchParams(location.search).get('panel') as keyof typeof panels;
createRoot(document.getElementById('root')!).render(panels[panel]);

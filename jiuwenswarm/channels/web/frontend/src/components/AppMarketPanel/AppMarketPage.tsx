import { AppMarketPanel, type AppEnvCheckHandler, type AppMarketEditHandler } from './index';

export function AppMarketPage({ onEditApp, onCheckEnv }: {
  onEditApp?: AppMarketEditHandler;
  onCheckEnv?: AppEnvCheckHandler;
}) {
  return (
    <div className="relative flex min-h-0 flex-1 flex-col overflow-hidden" data-testid="app-market-page">
      <AppMarketPanel onEdit={onEditApp} onCheckEnv={onCheckEnv} showPageHeader />
    </div>
  );
}

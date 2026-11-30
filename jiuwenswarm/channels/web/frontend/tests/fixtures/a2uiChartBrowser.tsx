// Copyright (c) Huawei Technologies Co., Ltd. 2026. All rights reserved.

import { useEffect, useState } from 'react';
import { createRoot } from 'react-dom/client';
import { A2UIProvider, type A2UIClientEventMessage } from '@a2ui/react';
import { injectStyles } from '@a2ui/react/styles';
import i18next from 'i18next';
import { I18nextProvider } from 'react-i18next';
import { A2UIMessageContent } from '../../src/features/a2ui/A2UIMessageContent';
import en from '../../src/i18n/locales/en.json';
import zh from '../../src/i18n/locales/zh.json';
import '../../src/styles/foundation.css';
import '../../src/styles/themes/default/light.css';
import '../../src/index.css';
import '../../src/features/a2ui/a2ui.css';
import './a2uiChartBrowser.css';

interface RenderOptions {
  content: string;
  messageId?: string;
  disableInteraction?: boolean;
  width?: number;
}

interface ChartBrowserFixture {
  render: (options: RenderOptions) => Promise<void>;
  renderMany: (messages: RenderOptions[]) => Promise<void>;
  setWidth: (width: number) => Promise<void>;
  setLocale: (locale: string) => Promise<void>;
  setTheme: (mode: 'light' | 'dark') => void;
  actionCount: () => number;
}

declare global {
  interface Window {
    a2uiChartFixture: ChartBrowserFixture;
  }
}

void i18next.init({
  lng: 'en',
  fallbackLng: 'en',
  interpolation: { escapeValue: false },
  resources: {
    en: { translation: en },
    zh: { translation: zh },
  },
});
injectStyles();

let actionsReceived = 0;
const afterPaint = () =>
  new Promise<void>((resolve) => {
    requestAnimationFrame(() => requestAnimationFrame(() => resolve()));
  });

function FixtureApp() {
  const [messages, setMessages] = useState<RenderOptions[]>([{ content: '' }]);
  const [width, setWidth] = useState(960);

  useEffect(() => {
    window.a2uiChartFixture = {
      async render(next) {
        setMessages([next]);
        if (next.width !== undefined) setWidth(next.width);
        await afterPaint();
      },
      async renderMany(nextMessages) {
        setMessages(nextMessages);
        await afterPaint();
      },
      async setWidth(nextWidth) {
        setWidth(nextWidth);
        await afterPaint();
      },
      async setLocale(locale) {
        await i18next.changeLanguage(locale);
        await afterPaint();
      },
      setTheme(mode) {
        const root = document.documentElement;
        root.dataset.colorMode = mode;
        root.dataset.theme = mode === 'dark' ? 'browser-dark' : 'default';
        root.style.setProperty('--color-text-primary', mode === 'dark' ? '#f4f4f5' : '#191919');
        root.style.setProperty('--color-text-secondary', mode === 'dark' ? '#a1a1aa' : '#777777');
        root.style.setProperty('--color-text-chat', mode === 'dark' ? '#e4e4e7' : '#3f3f46');
        root.style.setProperty('--color-border-strong', mode === 'dark' ? '#52525b' : '#d4d4d8');
        root.style.setProperty('--color-border-default', mode === 'dark' ? '#3f3f46' : '#e4e4e7');
        root.style.setProperty('--color-surface-card', mode === 'dark' ? '#18181b' : '#ffffff');
        document.body.style.background = mode === 'dark' ? '#09090b' : '#f5f7f9';
      },
      actionCount: () => actionsReceived,
    };
    return () => {
      delete window.a2uiChartFixture;
    };
  }, []);

  return (
    <main
      className="a2ui-chart-browser"
      data-testid="a2ui-chart-browser"
      style={{ width }}
    >
      {messages.map((options, index) => (
        <A2UIMessageContent
          key={options.messageId ?? `browser-fixture-${index}`}
          content={options.content}
          messageId={options.messageId ?? `browser-fixture-${index}`}
          disableInteraction={options.disableInteraction ?? false}
        />
      ))}
    </main>
  );
}

function handleAction(_message: A2UIClientEventMessage) {
  actionsReceived += 1;
}

createRoot(document.getElementById('root')!).render(
  <A2UIProvider onAction={handleAction}>
    <I18nextProvider i18n={i18next}>
      <FixtureApp />
    </I18nextProvider>
  </A2UIProvider>,
);

import { readFileSync } from 'node:fs';

import { describe, expect, it, vi } from 'vitest';

import type { DocumentId } from './documentIdentity';
import { documentWithId, isDocumentOpen, whenDocument, type WpsObject } from './wpsDocument';

/** Each WPS app's shell folder: the surface it edits, its open documents and the active one, and its pane. */
const APPS = {
  wpp: ['presentation', 'Presentations', 'ActivePresentation', 'taskpane.wps-presentation.html'],
  et: ['workbook', 'Workbooks', 'ActiveWorkbook', 'taskpane.wps-spreadsheet.html'],
  wps: ['document', 'Documents', 'ActiveDocument', 'taskpane.wps-writer.html'],
} as const;
type App = keyof typeof APPS;
const SHELL_URL = 'http://127.0.0.1:19001/office/wps/wpp/index.html';
const presentationWithId = (application: WpsObject, id: DocumentId) => documentWithId(application, 'presentation', id);

const collection = <T>(items: T[]) => ({
  get Count() { return items.length; }, Item: (index: number) => items[index - 1],
});

/** An open presentation; a copy of another carries its document properties, the GUID among them. */
function presentation(name: string, copyOf?: WpsObject): WpsObject {
  const properties: { Name: string; Value: unknown }[] = copyOf
    ? Array.from({ length: copyOf.CustomDocumentProperties.Count }, (_, at) => ({
      ...copyOf.CustomDocumentProperties.Item(at + 1) }))
    : [];
  const add = (Name: string, _link: boolean, _type: number, Value: unknown) => properties.push({ Name, Value });
  return { Name: name, FullName: `/decks/${name}`,
    CustomDocumentProperties: Object.assign(collection(properties), { Add: add }) };
}

/**
 * WPS with ``docs`` open and ``app``'s shell loaded; ``click`` presses the ribbon button on a document, ``activate``
 * switches to its tab.
 */
function wps(app: App, ...docs: WpsObject[]) {
  const [, open, active] = APPS[app];
  const panes: { ID: string; url: string; Visible: boolean; Width?: number; window: string }[] = [];
  const storage = new Map<string, string>();
  const listeners = new Map<string, () => void>();
  /** The WPS window each document's tab is in; all start in the first. */
  const windowOf = new Map<WpsObject, string>();
  const activeWindow = () => windowOf.get(application[active] as WpsObject) ?? 'window-1';
  const application: WpsObject = {
    ApiEvent: { AddApiEventListener: (event: string, listener: () => void) => listeners.set(event, listener) },
    get ActiveMainWindow() {
      return { GetTaskPanes: () => panes.filter(pane => pane.window === activeWindow()).map(pane => pane.ID) };
    },
    [open]: collection(docs),
    PluginStorage: { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => {
      storage.set(key, value);
    } },
    CreateTaskPane: (url: string) => panes[panes.push({
      ID: `pane-${panes.length}`, url, Visible: false, window: activeWindow() }) - 1],
    GetTaskPane: (id: string) => panes.find(pane => pane.ID === id),
  };
  const window: Record<string, (...args: unknown[]) => unknown> = {};
  const alerts: string[] = [];
  const shell = ['shell.js', `${app}/main.js`]
    .map(file => readFileSync(new URL(`../public/wps/${file}`, import.meta.url), 'utf8')).join('\n');
  new Function('Application', 'window', 'location', 'devicePixelRatio', 'alert', shell)(
    application, window, new URL(`../${app}/index.html`, SHELL_URL), 2, (message: string) => alerts.push(message));
  window.OnAddinLoad({});
  return { application, panes, alerts, window, open: (doc: WpsObject) => docs.push(doc), click(doc: WpsObject) {
    application[active] = doc;
    window.OnAction({ Id: 'WorkSwarm.ShowTaskPane' });
  }, activate(doc: WpsObject) {
    application[active] = doc;
    listeners.get('WindowActivate')?.();
  }, moveToNewWindow(doc: WpsObject, window: string) {
    windowOf.set(doc, window);
    application[active] = doc;
    listeners.get('WindowActivate')?.();
  } };
}

describe('the WPS shell', () => {
  it.each(Object.keys(APPS) as App[])('opens one pane per document in %s, which finds its document by the GUID the '
    + 'shell wrote into it', app => {
    const [surface, , , page] = APPS[app];
    const [plan, budget] = [presentation('Plan'), presentation('Budget')];
    const host = wps(app, plan, budget);
    host.click(plan);
    host.click(budget);
    host.click(plan);

    expect(host.panes.map(pane => pane.Visible)).toEqual([true, false]);
    const urls = host.panes.map(pane => new URL(pane.url));
    expect(urls.map(url => url.pathname)).toEqual(Array(2).fill(`/office/${page}`));
    const [planPane, budgetPane] = urls.map(url => url.searchParams.get('doc') as DocumentId);
    expect(documentWithId(host.application, surface, planPane)).toBe(plan);
    expect(documentWithId(host.application, surface, budgetPane)).toBe(budget);
  });

  it.each(Object.keys(APPS) as App[])('shows the pane of the document whose tab the user switches to in %s, while '
    + 'a pane shows', app => {
    const [plan, budget, notes] = [presentation('Plan'), presentation('Budget'), presentation('Notes')];
    const host = wps(app, plan, budget, notes);
    host.activate(budget);
    expect(host.panes).toEqual([]);

    host.click(plan);
    host.activate(budget);
    expect(host.panes.map(pane => pane.Visible)).toEqual([false]);
    host.activate(plan);
    expect(host.panes.map(pane => pane.Visible)).toEqual([true]);
    host.activate(budget);
    host.click(budget);
    const [planPane, budgetPane] = host.panes.map(pane => new URL(pane.url).searchParams.get('doc') as DocumentId);
    const [surface] = APPS[app];
    expect([planPane, budgetPane].map(id => documentWithId(host.application, surface, id))).toEqual([plan, budget]);
    host.activate(plan);
    expect(host.panes.map(pane => pane.Visible)).toEqual([true, false]);
    host.activate(budget);
    expect(host.panes.map(pane => pane.Visible)).toEqual([false, true]);

    host.activate(notes);
    expect(host.panes.map(pane => pane.Visible)).toEqual([false, false]);
    expect(notes.CustomDocumentProperties.Count).toBe(0);

    host.activate(plan);
    host.click(plan);
    host.activate(budget);
    expect(host.panes.map(pane => pane.Visible)).toEqual([false, false]);
  });

  it.each(Object.keys(APPS) as App[])('opens a pane in the window a document\'s tab was moved to in %s, and leaves '
    + 'the panes of the other window alone', app => {
    const [plan, budget] = [presentation('Plan'), presentation('Budget')];
    const host = wps(app, plan, budget);
    host.click(plan);
    host.click(budget);
    host.moveToNewWindow(budget, 'window-2');
    host.click(budget);

    const shown = host.panes.filter(pane => pane.Visible);
    expect(shown.map(pane => pane.window)).toEqual(['window-1', 'window-2']);
    expect(new URL(shown[1].url).searchParams.get('doc')).toBe(new URL(host.panes[1].url).searchParams.get('doc'));
    host.activate(plan);
    expect(host.panes.filter(pane => pane.Visible).map(pane => pane.ID)).toEqual(['pane-0', 'pane-2']);
  });

  it.each(Object.keys(APPS) as App[])('hides the pane on a switch to a document in protected view in %s, and opens '
    + 'panes beside it', app => {
    const [plan, budget] = [presentation('Plan'), presentation('Budget')];
    const download: WpsObject = { Name: 'Download', FullName: '/downloads/Download',
      get CustomDocumentProperties(): never { throw new Error('protected view'); } };
    const host = wps(app, plan, download, budget);
    host.click(plan);
    host.activate(download);
    expect(host.panes.map(pane => pane.Visible)).toEqual([false]);

    host.click(budget);
    expect(host.alerts).toEqual([]);
    expect(host.panes.map(pane => pane.Visible)).toEqual([false, true]);
  });

  it('gives a copy opened beside its presentation a GUID of its own; a pane refuses a GUID two decks share', () => {
    const plan = presentation('Plan.pptx');
    const host = wps('wpp', plan);
    host.click(plan);
    const copy = presentation('Plan (2).pptx', plan);
    host.open(copy);
    const [planId] = host.panes.map(pane => new URL(pane.url).searchParams.get('doc') as DocumentId);
    expect(() => presentationWithId(host.application, planId)).toThrow(/同一个标识/);

    host.click(copy);
    host.click(plan);
    expect(host.panes).toHaveLength(2);
    const [planPane, copyPane] = host.panes.map(pane => new URL(pane.url).searchParams.get('doc') as DocumentId);
    expect(planPane).toBe(planId);
    expect(presentationWithId(host.application, planPane)).toBe(plan);
    expect(presentationWithId(host.application, copyPane)).toBe(copy);
  });

  it('names the ribbon icon by a path WPS appends to the add-in URL', () => {
    const icon = String(wps('wpp').window.GetImage());
    expect(icon).not.toMatch(/^[a-z]+:/);
    expect(new URL(icon, SHELL_URL).pathname).toBe('/office/assets/icon-80.png');
  });

  it('tells the user when a presentation refuses its GUID, as protected view may', () => {
    const locked = presentation('Locked.pptx');
    locked.CustomDocumentProperties.Add = () => { throw new Error('The document is read-only'); };
    const host = wps('wpp', locked);
    host.click(locked);
    expect(host.panes).toEqual([]);
    expect(host.alerts).toEqual(['WorkSwarm 无法在这份演示文稿中打开：The document is read-only']);
  });
});

describe('a pane whose WPS document closes', () => {
  it('finds its document gone once it closes, and back once it opens again', () => {
    const plan = presentation('Plan.pptx');
    const host = wps('wpp', plan);
    host.click(plan);
    const id = new URL(host.panes[0].url).searchParams.get('doc') as DocumentId;
    const open = host.application.Presentations as { Item: (index: number) => WpsObject; Count: number };
    expect(isDocumentOpen(host.application, 'presentation', id)).toBe(true);

    host.application.Presentations = collection([]);
    expect(isDocumentOpen(host.application, 'presentation', id)).toBe(false);
    expect(() => presentationWithId(host.application, id)).toThrow(/已经关闭/);

    host.application.Presentations = open;
    expect(isDocumentOpen(host.application, 'presentation', id)).toBe(true);
  });

  it('acts once on the first check that finds the document closed, past checks that fail', () => {
    vi.useFakeTimers();
    try {
      const checks = [true, 'busy', false, false];
      let closed = 0;
      whenDocument(false, () => {
        const next = checks.shift();
        if (next === 'busy') throw new Error('WPS is busy');
        return next as boolean;
      }, () => { closed += 1; }, 2_000);

      vi.advanceTimersByTime(4_000);
      expect(closed).toBe(0);
      vi.advanceTimersByTime(2_000);
      expect(closed).toBe(1);
      vi.advanceTimersByTime(10_000);
      expect(closed).toBe(1);
      expect(checks).toEqual([false]);
    } finally {
      vi.useRealTimers();
    }
  });
});

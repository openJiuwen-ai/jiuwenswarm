/* global Application, WPS_Enum, alert */
/**
 * The page a WPS app loads for the add-in (``<app>/index.html``), shared by the apps: each app's ``main.js`` calls
 * ``wpsShell`` with its documents and page. The ribbon button opens the task pane of the document the user works
 * in. WPS has one task pane per window, not per document, so each document gets a pane of its own in each window
 * it is shown in, opened with the document's GUID (``?doc=``), which the shell first writes into the document's
 * custom document properties; the pane finds its document by it (src/wpsDocument.ts).
 */

/** ``DOCUMENT_ID_SETTING`` of src/documentIdentity.ts. */
const DOCUMENT_ID = 'jiuwenswarm.doc_id';
/** Each document's panes by its GUID, one in each window it was opened in, kept for the WPS session. */
const PANES = 'jiuwenswarm.task_panes';
const MSO_PROPERTY_TYPE_STRING = 4;
const PANE_WIDTH = 460;

/**
 * The ribbon's callbacks for one app: ``documents`` and ``active`` name its collection of open documents and the
 * active one (``Workbooks``, ``ActiveWorkbook``), ``activated`` the app's events of another document becoming the
 * active one, ``page`` the pane's page and ``noun`` the document as the user calls it.
 */
function wpsShell({ documents, active, activated, page, noun }) {
  function OnAddinLoad(ribbonUI) {
    Application.ribbonUI = ribbonUI;
    if (typeof Application.Enum !== 'object' && typeof WPS_Enum === 'object') Application.Enum = WPS_Enum;
    for (const event of activated) Application.ApiEvent?.AddApiEventListener?.(event, followActiveDocument);
    return true;
  }

  function idProperty(doc) {
    const properties = doc.CustomDocumentProperties;
    for (let index = 1; index <= properties.Count; index += 1) {
      const property = properties.Item(index);
      if (property.Name === DOCUMENT_ID) return property;
    }
    return null;
  }

  /**
   * The document's GUID, written into it the first time. A copy of a file carries the file's GUID: of the open
   * documents that share one, the first opened keeps it and each other gets a new one, so no pane edits the
   * original while the user works in the copy.
   */
  function documentId(doc) {
    const own = idProperty(doc);
    if (!own) {
      const id = crypto.randomUUID();
      doc.CustomDocumentProperties.Add(DOCUMENT_ID, false, MSO_PROPERTY_TYPE_STRING, id);
      return id;
    }
    const shared = String(own.Value);
    const open = Application[documents];
    const holders = [];
    for (let index = 1; index <= open.Count; index += 1) {
      const other = open.Item(index);
      if (savedIdOf(other) === shared) holders.push(idProperty(other));
    }
    for (const property of holders.slice(1)) property.Value = crypto.randomUUID();
    return String(own.Value);
  }

  /** The GUID the document carries, if any: one in protected view, which refuses its properties, carries none. */
  function savedIdOf(doc) {
    try {
      const own = doc ? idProperty(doc) : null;
      return own ? String(own.Value) : null;
    } catch {
      return null;
    }
  }

  function paneOf(id) {
    try {
      return id ? Application.GetTaskPane(id) : null;
    } catch {
      return null;
    }
  }

  /**
   * Of the add-in's panes, as ``[GUID, pane ID]``, those in the WPS window the user works in: a pane shows only in the
   * window it was created in.
   */
  function panesHere(panes) {
    const here = new Set(Application.ActiveMainWindow.GetTaskPanes().map(String));
    return Object.entries(panes).flatMap(([doc, ids]) => ids.filter(id => here.has(String(id))).map(id => [doc, id]));
  }

  function OnAction() {
    try {
      showPaneOf(Application[active], true);
    } catch (error) {
      // Protected view, for one, may refuse the GUID's document property: say so rather than do nothing.
      alert(`WorkSwarm 无法在这份${noun}中打开：${error instanceof Error ? error.message : String(error)}`);
    }
    return true;
  }

  /** Panes hidden only because the active document has none in their window: its own comes back. */
  const hiddenToFollow = new Set();

  function savedPanes() {
    return JSON.parse(Application.PluginStorage.getItem(PANES) || '{}');
  }

  /**
   * The user switched to another document's tab. The window's pane still edits the document it was opened on, so
   * while a pane shows, the active document's own pane takes its place; a document the user never opened a pane on
   * gets none, and is left unmarked.
   */
  function followActiveDocument() {
    const here = panesHere(savedPanes());
    if (!here.some(([, paneId]) => hiddenToFollow.has(paneId) || paneOf(paneId)?.Visible)) return;
    const doc = Application[active];
    const own = savedIdOf(doc);
    if (own !== null && here.some(([docId, paneId]) => docId === own && paneOf(paneId))) {
      showPaneOf(doc, false);
      return;
    }
    for (const [, paneId] of here) {
      const shown = paneOf(paneId);
      if (!shown?.Visible) continue;
      shown.Visible = false;
      hiddenToFollow.add(paneId);
    }
  }

  /**
   * Show ``doc``'s pane in the active window and hide that window's others; ``toggle`` hides it instead when it shows
   * already. A document moved to another window gets a pane there: its pane stays in the window it was created in.
   */
  function showPaneOf(doc, toggle) {
    if (!doc) return;
    const id = documentId(doc);
    const panes = savedPanes();
    const here = panesHere(panes);
    for (const [, paneId] of here) hiddenToFollow.delete(paneId);
    let pane = paneOf(here.find(([docId]) => docId === id)?.[1]);
    if (!pane) {
      const url = new URL(`../../${page}`, location.href);
      url.searchParams.set('doc', id);
      pane = Application.CreateTaskPane(url.href);
      pane.Width = Math.round(PANE_WIDTH * devicePixelRatio);
      panes[id] = [...(panes[id] ?? []), pane.ID];
      Application.PluginStorage.setItem(PANES, JSON.stringify(panes));
    }
    const visible = !toggle || !pane.Visible;
    for (const [, paneId] of here) {
      const shown = String(paneId) === String(pane.ID) ? null : paneOf(paneId);
      if (shown) shown.Visible = false;
    }
    pane.Visible = visible;
  }

  function OnGetEnabled() {
    return Boolean(Application[active]);
  }

  /** WPS appends what this returns to the add-in's URL, so it is a path relative to the app's folder, not a URL. */
  function GetImage() {
    return '../../assets/icon-80.png';
  }

  Object.assign(window, { OnAddinLoad, OnAction, OnGetEnabled, GetImage });
}

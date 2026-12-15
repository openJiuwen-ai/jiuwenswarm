# WebUI plugin interactions

The [S_17 authoritative props specification](../docs/specs/S_17_webui-component-props.md) defines all component fields, defaults, nested structures, events and affected features.
Plugin declarations, backend validation and frontend rendering must follow it. Update that specification first, then synchronize the three implementations and their callers. This guide provides usage examples rather than a separate property reference.

Button and Text use the string prop `value` for text and reject `props.children`. Their adapters render `value` as React content. Node-level `children` remains reserved for components that allow nested nodes.

Plugins publish trees through `ops.ui.render` and bind business actions with node events:

```python
RenderNode(
    "Button",
    {"value": "Refresh"},
    events={"ui.click": {"id": "refresh", "args": {"section": "summary"}}},
)
```

Declaring a component does not enable its browser renderer. Plugin validation covers 21 catalog components (including `Avatar`, `FileTree`, `FilePreview`, `Dropdown` and `Icon`).
See the [component contract](../../channels/web/frontend/src/features/webui/docs/specs/S_01_components.md).

All browser interactions use `webui.dispatch`. The host takes the node path and revision from the displayed instance:

```json
{
  "event": "ui.click",
  "session_id": "s1",
  "target": {"slot_id": "conversation.input.below", "package_id": "pkg.demo", "instance_key": "main"},
  "payload": {"node_key": "0", "revision": 3, "action_id": "refresh", "args": {"section": "summary"}, "data": {}}
}
```

The server validates the instance, revision, node, event, action, arguments and data before entering plugin handlers.
Handlers read editable values from `event.event_input.payload["data"]`. The args object must match the declaration.
Input changes carry `{value, isComposing}`, Switch events carry `{checked}`, and Slider changes carry `{value}`.
The initial `ui.ready` normally has an empty payload and requires no existing instance; `application.entry` uses `{"reason": "first_visit"}`.

Declare a text input as follows:

```python
RenderNode(
    "Input",
    {"value": "Beijing", "ariaLabel": "City", "allowClear": True},
    events={
        "ui.change": {"id": "city.edit"},
        "ui.press_enter": {"id": "city.submit"},
    },
)
```

The `ui.change` handler receives composition drafts and a committed value with `isComposing=False`.
Check that flag when processing complete text only. The clear button submits an empty string.
The value and defaultValue props initialize the local draft. A valid replace reinitializes it;
a rejected frame preserves the current input. Disabled, read-only and disconnected inputs do not send changes.

The `ui.press_enter` handler receives `{value}` with the current draft when Enter is pressed, including an empty string.
Bind it independently of change; an input can declare Enter alone. Enter used to confirm composition does not submit.
Disabled, read-only and disconnected inputs do not submit. Each valid submission is sent without waiting for prior receipts.

Bind `"ui.click": {"id": "city.inspect"}` to receive input clicks with the current draft as `{value}`.
Read-only inputs allow clicks. Disabled or disconnected inputs do not send them; unbound clicks keep the default input behavior.

Declare a switch as follows:

```python
RenderNode(
    "Switch",
    {"defaultChecked": True, "ariaLabel": "Enabled"},
    events={"ui.change": {"id": "enabled.change"}},
)
```

The handler reads the boolean checked value from data. checked takes precedence over defaultChecked.
A valid replace reinitializes the state without sending change. Disabled, loading or disconnected switches are disabled;
without a change binding, the switch can still update its local state.
Bind `"ui.click": {"id": "enabled.inspect"}` independently to receive the new `{checked}` state after a click.
When both events are bound, a click sends change followed by click. Bind change alone to handle state changes only.

A select can bind selection, search and clear actions together:

```python
RenderNode(
    "Select",
    {"options": [{"value": "bj", "label": "Beijing"}], "showSearch": True, "allowClear": True},
    events={
        "ui.select": {"id": "city.choose"},
        "ui.search": {"id": "city.search"},
        "ui.clear": {"id": "city.clear"},
    },
)
```

The popup matches the select width by default. In a compact toolbar, set `popupMatchSelectWidth` to `false` to fit the option labels. Ant Design also disables virtual scrolling in this mode.

These actions send `{value}`, `{searchValue}` and `{}` respectively. Each binding is optional.
In multiple mode, select still sends the single option just selected. Bind `"ui.change": {"id": "city.change"}`
to receive the entire selection as `{value}`, including deselection and clearing. Single selection uses a string or number,
or null after clearing; multiple/tags mode uses an array.
value takes precedence over defaultValue; a valid replace reinitializes selection. Disabled or disconnected selects cannot be used.

Prefer small/medium/large component sizes; sm/md/lg remain aliases. Switch/Card support small/medium only,
and Avatar uses `src` and also accepts default and numeric pixel sizes.
Text style props follow Ant Design `Typography.Text` (`type`, `strong`, `italic`, `underline`, `delete`, `code`, `mark`, `keyboard`, `disabled`, `ellipsis`); Button style props follow Ant Design `Button` (`type`, `color`, `variant`, `shape`, `size`, `danger`, `ghost`, `disabled`, `block`, `loading`, `href`, `target`, `icon`, `iconPlacement`, `aria-label`): `color` accepts the 13 preset colors, `loading` accepts a boolean or `{delay}`, `href` is validated as HTTP(S) or relative, and `target` requires `href`. Icon-only buttons require a nonempty `aria-label`.
Avatar accepts text through props.children and native style.backgroundColor/color/fontSize. Colors use 3-, 4-, 6- or 8-digit hexadecimal notation; fontSize is numeric from 1 to 4096 pixels and gap from 0 to 4096. AntD handles image priority and text after image failure. Empty avatars are allowed, name is rejected, and the host does not derive initials or colors.
Dropdown requires exactly one trigger source: icon or nonempty children; icon triggers also require a nonempty ariaLabel.
An `Icon` renders one whitelisted Lucide icon on its own. `name` is required and limited to the shared whitelist (including the `refresh` alias); `size` accepts small/medium/large (sm/md/lg aliases). Without `aria-label` it is decorative and hidden from the accessibility tree; when provided it must be nonempty and becomes the accessible name. Icon has no children and no events.
application.menu.main accepts native Box/Card trees without an Iframe. Panel/Iframe root-only restrictions still apply.

A tree select can bind node selection, the whole selection value and clearing separately:

```python
RenderNode(
    "TreeSelect",
    {"treeData": [{"value": "root", "title": "All", "children": [{"value": "bj", "title": "Beijing"}]}],
     "allowClear": True},
    events={
        "ui.select": {"id": "node.choose"},
        "ui.change": {"id": "node.change"},
        "ui.clear": {"id": "node.clear"},
    },
)
```

Selecting a node sends that node as `{value}`. change sends the whole selection: a string in single mode,
an array in multiple or treeCheckable mode, and null or an empty array after clearing.
The clear action additionally sends `{}`. Each binding is optional.
treeData keys default to their values and search filters by title; disabled or disconnected tree selects cannot be used.

A slider sends a numeric `{value}` to ui.change while dragging or using the keyboard:

```python
RenderNode(
    "Slider",
    {"value": 20, "min": 0, "max": 100, "step": 1, "ariaLabel": "Intensity"},
    events={"ui.change": {"id": "level.change"}},
)
```

Every valid change is sent independently without merging intermediate values; without a binding the slider still adjusts locally.
The value must match min/max and the step; disabled or disconnected sliders cannot be used.

A tab container sends the active key to ui.change when switching:

```python
RenderNode(
    "Tabs",
    {"items": [
        {"key": "one", "label": "Overview", "children": [RenderNode("Text", {"value": "First page"})]},
        {"key": "two", "label": "Details", "children": [RenderNode("Text", {"value": "Second page"})]},
    ]},
    events={"ui.change": {"id": "tab.change"}},
)
```

Hidden pages do not dispatch events and keep their local state by default; with destroyOnHidden they reinitialize after switching back.
Disabled tabs and disconnected sessions cannot switch, and tab content also counts toward the depth and node budgets.

Legacy action components and legacy event names (`ui.press`, `ui.toggle`, `ui.input`) are removed:
nodes only accept catalog components, and interactions are declared through `events` with `ui.click`,
`ui.change`, `ui.press_enter`, `ui.select`, `ui.search` and `ui.clear`.
Handlers read event data from `payload["data"]`; action declarations are no longer supported.
Downstream frames use schema_version=1.

`application.entry` uses application scope and the current Web connection, without a session. It mounts on first visit and stores a browser visit marker after ready is accepted; later refreshes skip it. Clear or failure closes the entry. `application.sidebar.footer`, `application.menu`, `application.menu.main`, `task.function` and `task.function.main` also use application scope. Menu and task navigation and their pages work in an empty conversation and retain their instances across session changes. Handlers for application-scoped slots receive `ops.session_context = None` and should pass `session_id=""` (or reuse `request.target.session_id`) without `scope="session"`; legacy `application.menu` plugins that require `ops.session_context` or specify `scope="session"` must migrate and reload. Other slots default to a real session; the settings slot also accepts explicit application scope.
See [F_07](../docs/features/F_07_ui-contributions.md) for file components, request validation and acknowledgements.

## Plugin file pages

Obtain a plugin- and session/connection-scoped output directory with `ops.ui.create_resource_dir()`.
Write HTML, CSS and other page files inside `async with directory:`. After leaving the write context,
call `ops.ui.asset_url("index.html", resource_id=directory.resource_id)` and render that URL with Iframe.src.
Relative child resources remain in the same directory; `src={"zh": ..., "en": ...}` follows the host language.
Use `ops.ui.asset_url("page.css")` for existing files under the installed plugin's assets directory; static files are read in place.
Release the previous output after successful frame delivery, or the new output on failure/cancellation.
[S_19](../docs/specs/S_19_webui-resources.md) defines access, publication and cleanup.

Use the shared cancellation helper for blocking writes in a thread. Repeated cancellation must not allow
the directory to be deleted before the writer finishes:

```python
import asyncio
from jiuwenswarm.extensions_v2.webui.resources import complete_before_cancel

async with directory:
    await complete_before_cancel(asyncio.to_thread(write_page, directory.path))
```

Cancellation propagates after the operation finishes; a simultaneous I/O failure becomes its `__cause__`.
File routes permit sandboxed ES modules and relative JSON requests while retaining sandbox and resource validation.

## Build a WebUI page plugin

This example adds a sidebar button for a density preference, shows a message above the composer in an existing conversation, and edits the same preference in workspace settings. It displays and saves the preference while the host manages the layout.

### Brand launch artwork

In a brand manifest, `brand.splash` points to an image under `assets/`. If `brand.splashLayout` is omitted, the host uses a bounded image and a localized message. The host ignores the archived `brand.splashProgress` field.

Set `"splashLayout": "viewport"` and point `brand.splash` to a self-contained SVG for a full-window launch screen. The SVG defines the background, layout, and any waiting animation. Before the WebUI opens, Electron displays the artwork from the build. The first Web document and React use the brand image published in the workspace. The SVG can use `#zh` and `#en` for its languages, and `#zh-reduced-motion` and `#en-reduced-motion` for the system's reduced-motion preference. Embed all the artwork in the SVG. SVG image mode prevents scripts and external resource loads.

Provide both languages for `brand.title` (window and tab title) and `brand.splashLabel` (accessible image description in viewport mode). The SVG supplies any visible text in the viewport. The host removes the cover when the entry, authorized workspace, or startup error commits its first frame.

A desktop build can extract static artwork from the brand ZIP for the operating system and Electron launch screen. Once the WebUI opens, the workspace uses its installed, enabled and published brand extensions. When several brands are active, the most recently installed and published brand takes precedence. Upgrades and restarts preserve this order. Disabling or uninstalling the current brand reveals the preceding active brand. With none, the workspace uses the WorkSwarm appearance. Disabling or uninstalling the extension in My Extensions leaves the installed desktop application icon unchanged.

### First render and component events

```text
webui-quickstart/
  manifest.json
  assets/
    index.mjs
```

Save the following as `manifest.json`. The package ID and version together identify the installed package. To update an installed copy of the example, increase the version, for example to `1.0.1`.

```json
{
  "schemaVersion": 1,
  "package_type": "extension",
  "package": {
    "id": "example.webui.quickstart",
    "version": "1.0.0",
    "domain": "webui"
  },
  "display": {
    "name": {
      "zh": "插件入门",
      "en": "Plugin quickstart"
    },
    "description": {
      "zh": "体验页内槽位和本地存储",
      "en": "Try page slots and local storage"
    }
  },
  "frontend": {
    "entry": "assets/index.mjs"
  },
  "ui": {
    "apiVersion": 1,
    "items": [
      {
        "type": "web.slot.contribution",
        "id": "sidebar",
        "slot": "application.sidebar.footer",
        "scope": "application",
        "renderer": {
          "kind": "webui-tree"
        }
      },
      {
        "type": "web.slot.contribution",
        "id": "conversation",
        "slot": "conversation.input.above",
        "scope": "session",
        "renderer": {
          "kind": "webui-tree"
        }
      },
      {
        "type": "web.slot.contribution",
        "id": "preferences",
        "slot": "application.settings",
        "kind": "menu",
        "title": {
          "zh": "插件入门",
          "en": "Plugin quickstart"
        },
        "icon": "image",
        "location": {}
      },
      {
        "type": "web.slot.contribution",
        "id": "display",
        "slot": "application.settings",
        "kind": "section",
        "title": {
          "zh": "显示",
          "en": "Display"
        },
        "location": {
          "menu": "example.webui.quickstart::preferences"
        }
      },
      {
        "type": "web.slot.contribution",
        "id": "density",
        "slot": "application.settings",
        "scope": "application",
        "renderer": {
          "kind": "webui-tree"
        },
        "kind": "item",
        "instanceKey": "display-density",
        "title": {
          "zh": "密度偏好",
          "en": "Density preference"
        },
        "location": {
          "menu": "example.webui.quickstart::preferences",
          "section": "example.webui.quickstart::display"
        }
      }
    ]
  }
}
```

In the [slot catalog](../../resources/webui/slots.json), `id` identifies a slot and `scopes` lists the scopes it accepts. The sidebar footer `application.sidebar.footer` uses `application`. The area above the composer `conversation.input.above` uses `session` and mounts in an existing conversation. `rootComponents` lists the allowed root components where applicable, `strictRoot` requires a listed root type, and `declarationOnly` marks a slot that receives declarations. See [S_17](../docs/specs/S_17_webui-component-props.md) for components and events.

Use `location` to place menus and sections in `application.settings`. Only `kind: "item"` mounts a WebUI control. The item has `id: "density"`, so the `ui.ready` handler matches `{ viewId: "density" }`. Its `instanceKey` is `display-density`, which the handler can read through `ops.page.instanceKey`. See [S_18 settings locations](../docs/specs/S_18_settings-location.md).

Save the following as `assets/index.mjs`. The host imports the ES module and calls `register(registrar)` synchronously. A view receives `ui.ready` when it mounts. The button routes `ui.click` to its package handler by `actionId`, and `ops.ui.render` updates the mounted view. The views share a value through the same `ops.localStorage` key. Each view reads the saved value when it mounts.

```js
const key = 'display.density';

function densityLabel(compact, fromSettings) {
  const zh = compact ? '紧凑' : '舒适';
  const en = compact ? 'Compact' : 'Comfortable';
  return fromSettings
    ? { zh: '设置密度：' + zh, en: 'Settings density: ' + en }
    : { zh: '侧栏密度：' + zh, en: 'Sidebar density: ' + en };
}

function toggleButton(props) {
  return { component: 'Button', props, events: { 'ui.click': { id: 'toggle-density' } } };
}

async function renderPreference(ops) {
  const compact = (await ops.localStorage.get(key)) === 'compact';
  const fromSettings = ops.page.instanceKey === 'display-density';
  const label = densityLabel(compact, fromSettings);
  if (fromSettings) {
    await ops.ui.render({
      root: {
        component: 'Box',
        children: [
          { component: 'Text', props: { value: label } },
          toggleButton({ value: { zh: '在设置切换', en: 'Toggle in settings' } }),
        ],
      },
    });
    return;
  }

  await ops.ui.render({
    root: toggleButton({
      value: compact ? { zh: '紧凑', en: 'Fit' } : { zh: '舒适', en: 'Wide' },
      'aria-label': label,
      type: 'text',
      size: 'small',
    }),
  });
}

export function register(registrar) {
  registrar.registerEventHandler('ui.ready', (_, ops) => renderPreference(ops), { viewId: 'sidebar' });
  registrar.registerEventHandler('ui.ready', (_, ops) => renderPreference(ops), { viewId: 'density' });
  registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
    root: { component: 'Text', props: { value: { zh: '插件入门 · 当前会话', en: 'Plugin quickstart · Current conversation' } } },
  }), { viewId: 'conversation' });
  registrar.registerEventHandler('ui.click', async (_, ops) => {
    const mode = await ops.localStorage.get(key);
    await ops.localStorage.set(key, mode === 'compact' ? 'comfortable' : 'compact');
    await renderPreference(ops);
  }, { actionId: 'toggle-density' });
}
```

### 2. Build and import the ZIP

Run the following from the parent of the example directory. The resulting ZIP contains `manifest.json` and `assets/` at its root. The browser loads the ES module directly.

```sh
cd webui-quickstart
zip -r ../webui-quickstart-1.0.0.zip manifest.json assets
```

Open **Extensions → My Extensions** in the workspace. Use **Create from file** to import the ZIP. Enable the package if its switch is off.

### 3. Verify the example

1. Stay in the current section. The sidebar button shows **Wide**. Click it and check that its label changes to **Fit**.
2. Open an existing conversation. **Plugin quickstart · Current conversation** appears above the composer. Return to the blank new-conversation page and the conversation view unmounts.
3. Open **Settings → Plugin quickstart → Display**. The **Density preference** item shows **Settings density: Compact**. Click **Toggle in settings** and check that it shows **Settings density: Comfortable**.
4. Reload and confirm that the sidebar button shows **Wide**. Reopen the item and check that it still shows **Settings density: Comfortable**.

### Common installation errors

Installation details may include the English validation reason. Use these phrases to find the field to check.

| Validation reason | What to check |
| --- | --- |
| `package_type must be 'extension'`, `schemaVersion must be 1` | Use `package_type: "extension"` and the number `1` for `schemaVersion`. |
| `package.domain must be a nonempty string` | Set `package.domain` to `webui`. |
| `WebUI packages may contain browser modules only` | Omit `extensions` and declare the browser entry under `frontend.entry`. |
| `Unknown WebUI frontend field` | Use only `entry` under `frontend`. |
| `WebUI asset is missing or has an unsupported format` | Confirm that the entry exists under `assets/`, ends in `.js` or `.mjs`, and matches the exact path and case. |
| `Unsupported WebUI contributions` | Use the number `1` for `ui.apiVersion` and an array for `ui.items`. |
| `Invalid WebUI slot contribution`, `Invalid WebUI slot scope` | Check `type: "web.slot.contribution"`, the slot ID and its `scope`. |
| `Invalid WebUI slot renderer`, `settings items require the webui-tree renderer` | Add `renderer: { "kind": "webui-tree" }` to views and settings items. Omit `renderer` from menus and sections. |
| `invalid settings location` | Check the `location` of the menu, section or item. Reference a parent declared by a plugin as `package ID::declaration ID`. |
| `zip must contain manifest.json at its root or below one or two unambiguous wrapper directories` | Use the command above and check that the package root includes `manifest.json`. |

### Session WebSocket messages

Declare a view named `weather` with `scope: "session"` in `ui.items`. Register the first render and the session WebSocket handler in the package entry module. This example displays the total token count for each turn.

```js
export function register(registrar) {
  const target = { viewId: 'weather' };
  registrar.registerEventHandler('ui.ready', (_event, ops) => ops.ui.render({
    root: { component: 'Text', props: { value: { zh: '等待读数', en: 'Waiting for usage' } } },
  }), target);

  registrar.registerWsEventHandler('chat.usage_summary', (frame, ops) => {
    const total = frame.payload.usage?.total_tokens;
    if (!Number.isSafeInteger(total) || total < 0) return;
    return ops.ui.render({ root: { component: 'Text', props: { value: String(total) } } });
  }, target);
}
```

`registerWsEventHandler(eventName, handler, { viewId })` matches the exact event name and the mounted conversation. Each session view can register once per event name. The handler receives the read-only WebSocket event frame parsed by the Web Client. Read fields from `frame.payload` using the event's wire format. For a remote conversation, `frame.payload.session_id` is the service-qualified session key, such as `work:web_abc`. A request ID may appear on multiple frames, each delivered separately. After the first render is displayed or explicitly cleared, the host delivers session events received since mounting in arrival order. Conversations on an authenticated native remote connection use that connection.

The handler can use the mount's `ops.page` and `ops.ui.render`. Return a Promise for asynchronous work and pass `ops.page.signal` to cancellable operations. Write access ends when the handler finishes, the socket becomes invalid, the conversation changes, the view unmounts or the package deactivates. Each mount accepts up to 64 running or queued frames and discards new arrivals when full.


If a control is missing after installation, check that its slot is mounted. The console error `Invalid WebUI ready registration` indicates a `viewId` that does not match a view or settings item ID in the manifest.

Use `application.appearance` in the slot catalog for appearance declarations. This example focuses on page interaction. Other available operations are listed in the [page host types](../../channels/web/frontend/src/features/webuiExtensionsV2/extensionSdkTypes.ts).

### Add and remove instances with ops.ui.render

Page plugins and backend plugins share one instance management. They differ only in how a render request reaches the frontend: the request of a backend plugin is pushed over the WebSocket, the request of a page plugin is handed to the frontend inside the browser. Content from both sides passes the same validation and enters the same instance table.

The host mounts the slot before sending `ui.ready` to matching views. When switching plugin pages, the host releases the previous page before mounting the next one. A view can draw immediately on `ui.ready`. The notification reserves no space. The first frame creates the instance. Use `target` to add or remove instances in the same slot.

```js
const a = { viewId: 'inputProbe', instanceKey: 'A' };
await ops.ui.render({ target: a, root: cardA });          // Add A for the first time
await ops.ui.render({ target: a, root: updatedCardA });   // Update the same A; it keeps its place
await ops.ui.render({ target: a, mode: 'clear' });        // Remove A, free its place and revoke its callbacks
```

An instance leaves with its place, as a backend instance does. When the host of a place leaves, for example on a conversation switch or when the settings page closes, the frontend removes every instance of that place. When the place is back, the frontend notifies the plugin again, and the plugin submits the instances it wants shown. A page plugin therefore keeps the instances it added itself, and submits them again when it receives `ui.ready`. When a view is no longer shown, for example after its reply left the page or the conversation changed, the `ops.page.signal` it received with `ui.ready` aborts; a plugin can use it to drop what belonged to that time the view was shown.

- `viewId` has to name a view this package declared; the host derives the slot and scope from it. The plugin chooses `instanceKey`. Two views of one package may use the same `instanceKey`: their instances are independent. In the right panel, two such instances are two separate tabs, each opened by its own title from the plus list.
- The scope of the calling view decides where an instance can be added. A view in the application scope addresses application slots. A view in a conversation addresses the conversation slots of that conversation and the application slots. A plugin never changes instances of another package or another conversation.
- For the reply slots (`message.assistant.meta`, `conversation.turn.footer.actions`, `conversation.session.content.after`), `instanceKey` has to be the `requestId` of an assistant reply the conversation shows. For `application.settings`, it has to be a settings item key this package declared. A reply id needs no query: when a view of a reply slot receives `ui.ready`, `ops.page.instanceKey` is the id of the reply that view is shown for.
- A request without `target` applies to the instance that received the call. `target` only names the instance a frame goes to; it does not decide how long an instance stays. `ops.page.viewId` and `ops.page.instanceKey` name that instance.
- `visibleWhen: { key, default }` ties the instance to a client preference, the same one `Switch` uses through `preference`. With the preference off, the instance is hidden and frees its display place while the instance and its latest frame are kept. With the preference on, the latest frame shows again.
- `clear` accepts `mode` and an optional `target` only. A request with a `root`, with a `visibleWhen`, with a `windowRole`, with a `target` that has extra fields, or with a string `target` is refused, and every current frame stays as it was.
- A new instance needs a free display place in its slot. Each application scope or conversation keeps at most 32 instances that page plugins added; the frame a view draws at the position its host gave it is not counted, whichever key the host used, hidden ones included. When no place is left, `await ops.ui.render(...)` rejects with `error.code` `SLOT_FULL` or `INSTANCE_LIMIT`. Updating or clearing an instance that exists is never limited. A record that only reports an error takes no place and makes room for a frame.
- The frame of a view itself, sent without a `target` or with the position its host gave the view, is never limited: while a backend frame holds the place, it waits behind, and it shows when the place is free. A backend frame is shown first.
- A place that frees brings no new `ui.ready`; the next notification comes when the position appears again.
- When the position of the target is not shown, for example while the settings page is closed or shows another item, `render` rejects with `error.code` `TARGET_UNMOUNTED`. Keep the instance in the plugin and submit it after the view received `ui.ready`. Frames of backend plugins are not subject to this; that difference is kept.
- An `ApplicationSurface` has to show a page published for its own package: either the assets the service published for the package, or a page published with the package in this page. The rule is the same for both kinds of plugin, and neither may show a page of another package.
- After an instance clears itself from its own handler, the host runs no further render of that call. To clear other instances as well, clear them first and itself last.

The records a plugin keeps live in the memory of the current page only, so its instances have to be added again after a reload. The host releases them when their conversation is deleted or their package is deactivated.

### When page plugin changes appear

The workspace loads ordinary page plugins after receiving the initial service configuration. If loading fails, users can retry just the plugins without losing the current page or draft. Render views when they receive `ui.ready`.

Each launch automatically attempts at most one `application.splash`. The host selects the first WebUI declaration in ascending order of `order`, package ID and view ID, then registers its package and dependencies early. The workspace reuses those registrations and exposes the remaining views and settings only after configuration. If no WebUI splash is declared, the first enabled Gateway provider in the effective order is selected. Failure, skipping, or timeout ends the attempt. Manual previews and theme layering are unchanged.

After a user installs, enables, disables, reloads, or uninstalls a plugin in My Extensions, the current window checks the published index and applies any changes on the same page. Mounted views are retained when the publication is unchanged. A WebUI plugin waiting for a dependency may finish publishing in the background after the dependency is installed. Once publication succeeds, WebSocket windows that have signaled readiness automatically read the index again on the same page. Other windows check when the user enters another workspace section or reopens the app.

When the full index confirms that a plugin has been disabled or uninstalled, the browser immediately stops sending it events. If several packages leave together, the browser unregisters consumers before their dependencies. Running handlers can finish cleanup, but their old `ops` can no longer update the page or write to storage. Use `ops.page.signal` to cancel pending work. Re-enabling the plugin does not restore access for old handlers.

### In-page forms

The host provides only the AntD Form capability. `Form.Item.rules` declares string rules, and the browser validates them locally when a field loses focus and when the linked button is clicked: a failure shows the AntD errors and dispatches no `ui.click`; a pass places every field value in `ui.click.data`. Once a `Form` binds `"ui.change": {"id": "..."}`, any field change sends all current field values to that action as `{ values }`. This is how an extension learns what the user typed.

A check that needs a service is the extension's own work inside its `ui.click` handler, and its result is shown with a `Text` outside the Form. Each replace initializes fields from the new frame, including when a form has the same name or the same initial values. Input stays in the current form between frames. The host offers no validation callback, field-level error return or submission tracking; the extension handles repeated clicks, stale results and retries.

```js
export function register(registrar) {
  let message;
  const draw = (ops) => ops.ui.render({ root: { component: 'Box', props: { direction: 'column' }, children: [
    ...(message ? [{ component: 'Text', props: { value: message, type: 'danger' } }] : []),
    { component: 'Form', props: { name: 'signin' }, events: { 'ui.change': { id: 'form.edit' } }, children: [
      { component: 'Form.Item', props: { name: 'account', rules: [{ required: true, message: 'Enter an account' }] },
        children: [{ component: 'Input' }] },
    ] },
    { component: 'Button', props: { value: { zh: '登录', en: 'Sign in' }, form: 'signin' },
      events: { 'ui.click': { id: 'signin' } } },
  ] } });

  registrar.registerEventHandler('ui.ready', (_event, ops) => draw(ops), { viewId: 'sample' });
  registrar.registerEventHandler('ui.change', (_event, ops) => {
    if (!message) return;
    message = undefined;
    return draw(ops);
  }, { actionId: 'form.edit' });
  registrar.registerEventHandler('ui.click', async (event, ops) => {
    const accepted = await verifyAccount(event.input.data);
    if (!accepted) { message = { zh: '账号不可用', en: 'Account unavailable' }; return draw(ops); }
  }, { actionId: 'signin' });
}
```

`verifyAccount` is the extension's own service call. `event.input.data.values` of `ui.change` is an object of string values keyed by field name.

### Signing in and out

Declare the entry ID in `frontend.entryGate` and register it with `registrar.entry(id, { closeBehavior })`. Each time the host mounts the entry, it dispatches one `ui.ready`.

- A welcome entry without an account can call `await ops.entry.close()` to open the local workspace. A sign-in entry verifies the account and calls `await ops.entry.configureServices({ accountId, ... })` before closing in the same handler. A local account can supply its actual `accountId` alone. When the handler requests preparation, the handoff requires it to succeed. Failure or cancellation keeps the entry open. If the handler submitted a frame, the host waits for it to appear before handing off the window.
- The active entry package can call `await ops.entry.resetConfigureServices()` from a failure or renewal handler for its connection, or from a directed user action in one of its mounted workspace views. The host releases the workspace and mounts the entry again. Its new `ui.ready` handler decides whether to restore the account or display a form.
- Users install and enable login extensions in My Extensions. When exactly one published package declares `frontend.entryGate`, it supplies the workspace login entry and its native service declarations apply to its current publication. With zero or multiple login packages, the regular workspace opens.
- If the selected entry cannot load, register, start, or appear, the host ends the attempt, releases its connections and window permissions, and opens the local workspace with a notice.
- Once the startup descriptor confirms there is no required entry, optional extension loading and appearance preparation share a three-second wait. Late views can appear in the open workspace without replaying the startup animation. A displayed required entry hands off to the workspace after sign-in or its own skip flow.

### Desktop entry windows

A selected entry can declare one or more dedicated windows under `frontend.entryWindows`. Role names are 1–128 characters, start with a letter or digit, and allow letters, digits, dots, underscores, and hyphens. The host reserves `workspace`.

```json
{
  "entryGate": "account",
  "entryWindows": {
    "sign-in": { "width": 840, "height": 680, "minWidth": 640, "minHeight": 520,
      "frame": true, "controls": ["close", "minimize"] }
  }
}
```

- Use integer dimensions from 320 to 4096. Minimum dimensions must fit within the defaults. Electron clamps the initial and minimum dimensions to the target display's work area and centers the window there. `frame` selects the system frame and title bar. `controls` takes a list of permitted operations from `close`, `quit`, `minimize`, `toggleMaximize`, and `toggleFullscreen`. Each may appear once. An empty list disables entry controls. Electron configures the system controls on macOS and Windows. The Linux window manager owns native title bar controls. Electron still checks entry IPC and system close events.
- An entry driven by `ui.ready` can select its window with `ops.ui.render({ root, windowRole: 'sign-in' })`. The host presents the window after the frame commits. Omit `windowRole` from the first frame to use the host window. `windowRole` applies to the frame of the entry itself: it cannot be combined with `target`, and a `clear` request does not accept it. Such a request is refused as a whole, and every current frame stays as it was.
- A mounted entry action can call `ops.entry.present(role)` to switch windows while preserving the same page. `ops.entry.window()` reports the current role, initially `null` before the first selection. Regular browsers and entries without dedicated windows get `undefined`. Browser entries stay in the current tab.
- `ops.entry.control(action)` uses the current window's declared controls. An entry using the host window can call `close` and `quit`. System close and `close` follow `closeBehavior`. The default `host` hides the window on macOS and uses the user's Windows preference. `hide` hides the window, `close` closes the window, and `quit` exits the app. When permitted, `control('quit')` exits directly. Controls are unavailable during a transition. After an explicit close on macOS, reopen the app from the Dock.
- Each role must declare all four dimensions, `frame`, and `controls`.
- Call `ops.entry.credentialSupport()` for `{ supported, platform? }` to discover protected credential storage capability. macOS checks Keychain access when reading or saving a password. The first render and account list do not wait for Keychain authorization. Credentials belong to the active package and its chosen service `scope`. During the first render, use `ops.entry.credentials({ operation: 'list', scope })` to list accounts and `hasPassword`. An active entry action can also call `ops.entry.credentials({ operation, scope, account, ... })` to `read`, `save` or `forget` an account's credentials. Saving without a `password` removes the stored password for that account. Entry access ends on exit, full-page navigation or a package change.

### Native services for customer workspaces

The entry package declares service permissions by ID in `frontend.nativeServices`. The reserved `local` service declares `transport: "local"` and connects to the host Gateway. A remote WebSocket service declares `transport: "ws"` or `"wss"`, uses port 19000 by default and listens on `/ws`. An HTTP-only remote declares just its `http` endpoint. An ordinary local workspace, including one with display-only extensions, uses the Gateway's existing HTTP endpoints and `/ws`.

`http` declares an HTTP endpoint a remote serves besides or instead of its `/ws`: `transport` (`http` or `https`), `port`, and 1–32 distinct path prefixes `routes` that may be forwarded to. Each item of `requestBindings` is `{ phase, in, auth, name }` plus the field that selects the requests. With `phase: 'ws'`, `in` is `header` or `query`; `params` requires `method` to name the method. With `phase: 'http'`, `in` is `header`, `query` or `body`, and `path` selects a prefix inside `routes`. `auth` is the key of the credential in the connection's `auth` record, and `name` is the field it is written to. `local` may declare `ws` phase bindings only. A package declares at most 16 services, each with at most 32 bindings, with no two alike in phase, position, name and selector. A request is refused when a binding names a key the connection lacks.

In an entry handler, prepare the workspace with `ops.entry.configureServices({ accountId, local?, remote, visible, defaultConnection }, { signal? })`. A local service with credential bindings takes `local: { auth }`. Each remote is `{ id, host, accountId, auth }`. Credential keys come from the service's bindings and their values are nonempty strings. `visible` lists sources in display order and includes `defaultConnection`. The host rejects duplicate or undeclared IDs before registering any connection. It opens persistent service sockets at workspace activation.

An entry can also call `ops.entry.configureServices({ accountId })` to open the ordinary local Gateway workspace. A package that declares an HTTP-only service such as IAM for `ops.services.request` can use this form without registering a service connection. If `local` declares credential bindings, supply the corresponding `local.auth` in the full configuration.

To use remote models in local conversations, call `await ops.entry.importModels(serviceId)` after `configureServices` and before closing the entry in the same handler. Select a visible remote WebSocket service. The workspace must also include the declared `local` service as a visible source. The backend reads the remote catalog through the registered connection and saves callable model configurations to the local catalog. Model credentials stay on the backend. The plugin receives `{ imported, failed }` with counts of successful and failed saves. `models.list` provides the display catalog. The explicit import call makes the saved models available to the local workspace. Retrying updates the entries for the same source, account, and model ID.

If the remote service forwards its private model APIs through its registered host, call `ops.entry.importModels(serviceId, { apiBaseHostPolicy: 'connectionHostForPrivateIpv4' })`. For that import, the host uses the registered service host for model APIs on private IPv4 ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`) and keeps the model API's scheme, port and path. Loopback addresses follow the existing import rule. Public model API addresses come from the catalog.

Workspace caches are scoped to the entry package, entry account and configured services. A remote is identified by its service ID, remote account and connection endpoint (protocol, host and port). Reusing a service ID at another endpoint opens that workspace's own cache. Leaving or replacing a workspace revokes its registrations and clears the browser cache entries owned by the workspace and its individual services. Unloading a page revokes its registrations and retains its scoped caches so they can be restored after a refresh.

Local sessions and projects keep their raw IDs. A remote uses `<serviceId>:<rawId>`. For example, the host sends `web_abc` to the service `work` when opening `work:web_abc`. Home, `/chat` and the standard new-chat action use the default service. Explicit draft routes select local for `/chat/new` and work for `/chat/new/work`. Refresh preserves this choice. Before restoring history or cache, the host checks the entry package and account. A history entry owned by another account opens the current account's default page. A new tab with an unmarked address opens it using the current account's permissions.

Local and remote use the same Swarm protocol. `models.list` supplies models, groups and the active model. Select a model or group with structured `model_selection`. Pages of history use the cursors from `history.get` and `history.message`. A brand can set source icons and labels by package and source ID in `brand.sourceAppearance`. The local source is `workswarm.builtin/local`.

#### Choosing which failures renew credentials

A service may declare `errorMappings`. For example, a file service that uses HTTP 401 for expired credentials can declare the following rule.

```json
{
  "transport": "ws",
  "http": { "transport": "https", "port": 443, "routes": ["/files/"] },
  "errorMappings": [{ "source": "http.status", "code": 401, "to": "authRejected" }]
}
```

Rules match the exact source, code and type. Use `ws.handshake` with the integer HTTP status of a refused handshake, or `ws.close` with an abnormal upstream close code. Use `ws.response` for the string `code` on an `ok: false` response, or `ws.event` for the string `payload.code` on a `chat.error` event. Registered file requests use `http.status`. A service can declare each source and code pair once. The target `to` is a WebUI identifier.

Subscribe to `extension.message` with `{ sourcePackageId: "workswarm.builtin", name: "webui.service.failed" }`. The host delivers `{ serviceId, origin, source, rawCode?, mappedCode? }` to the current entry package. A missing upstream code omits `rawCode`. An absent or unmatched rule omits `mappedCode`. Upstream failures have `origin: "upstream"`. Files retain the HTTP status and body, failed RPCs use the original request ID and `chat.error` events keep their original data. A host refusal has `origin: "host"`. A `host.connection` refusal ends the stale registration. A `host.request` refusal ends only that request. The extension can display the failure, let the user act later, or reset the workspace and register again from its entry.

When a rule explicitly maps to `authRejected`, the host uses the confirmed credential revision to decide whether renewal is needed. For a new renewal, the same sender delivers `webui.service.authRejected` with `{ serviceId, phase, source, rawCode }`. Call `await ops.entry.updateServiceAuth(serviceId, auth)` in that handler to replace the connection's credentials with the same set of keys. Refusals on the same connection share an ongoing renewal. Late refusals of older credentials use the already confirmed replacement. After a successful update, each refused file request can be sent once more and each refused socket can reconnect once. The extension interprets account expiry and decides when to return to its entry. An upstream raw code spelled `authRejected` follows the same explicit mapping rules.

From its views, entry and service failure handlers, an extension can call `await ops.services.request(serviceId, { host, method, path, body?, auth, signal? })` on a declared HTTP route. Credentials apply to this call only. The result is `{ status, body }` with parsed JSON, plain text or `null` for an empty response. The extension interprets business failures inside HTTP 200 responses. A host refusal throws an error with a `code`. An unreachable upstream or timeout reports `NATIVE_SERVICE_UNAVAILABLE`.

A draft view reads `{ visible, current }` from `ops.conversation.services()`. `visible` lists the sources in display order. `current` is the execution location, with `local` denoting this computer. `await ops.conversation.setService(serviceId)` switches the draft to another visible location. The host remounts the view. WorkSwarm at that location handles `session.create`, chat requests and file access. Selecting the current location keeps the draft. Selecting a location outside `visible` throws. Outside a draft, `services()` returns `undefined`. An extension can draw a location picker in a draft slot such as `conversation.input.footer.actions`.


### Page plugin local storage

Page handlers use `ops.localStorage.get(key)`, `set(key, value)`, and `delete(key)` asynchronously. Every view of an active package shares its keys in the current browser, including when no Gateway is connected. An absent key returns `undefined`; a stored JSON `null` returns `null`. The last successful write wins and failures reject the Promise. Keys are nonblank strings of at most 128 UTF-8 bytes. JSON values are limited to 64 KiB and a nesting depth of 8. The host determines ownership from the active package. Gateway plugins retain their separate package and Gateway instance scope and queue commands with `ops.client.local_storage.set/delete`.

Page plugins can declare menus, sections and items in `application.settings`. The host composes the catalog and mounts the owning plugin. The plugin handles control events and decides how to persist values. See [S_18 settings locations](../docs/specs/S_18_settings-location.md).

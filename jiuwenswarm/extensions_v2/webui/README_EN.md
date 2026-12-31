# WebUI plugin interactions

The [S_17 authoritative props specification](../docs/specs/S_17_webui-component-props.md) defines all component fields, defaults, nested structures, events and affected features.
Plugin declarations, backend validation and frontend rendering must follow it. Update that specification first, then synchronize the three implementations and their callers. This guide provides usage examples rather than a separate property reference.

Button, Text and Title accept a string or a localized object in `value` and reject `props.children`. Their adapters render `value` as React content. Node-level `children` remains reserved for components that allow nested nodes.

Plugins publish trees through `ops.ui.render` and bind business actions with node events:

```python
RenderNode(
    "Button",
    {"value": "Refresh"},
    events={"ui.click": {"id": "refresh", "args": {"section": "summary"}}},
)
```

Declaring a component does not enable its browser renderer. See S_17 for the AgentServer component list (including `Avatar`, `FileTree`, `FilePreview`, `Dropdown` and `Icon`).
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

Page and AgentServer plugins can use `Title` for headings and `Input.Password` for password visibility. This example sends form values only on submission.

```python
RenderNode("Form", children=(
    RenderNode("Title", {"value": {"zh": "登录", "en": "Sign in"}, "level": 2}),
    RenderNode("Form.Item", {"name": "account"}, (RenderNode("Input", {"autoFocus": True}),)),
    RenderNode("Form.Item", {"name": "secret"}, (RenderNode("Input.Password", {"visibilityToggle": True}),)),
    RenderNode("Button", {"value": {"zh": "登录", "en": "Sign in"}, "htmlType": "submit"},
               events={"ui.click": {"id": "sign-in"}}),
))
```

Masking only affects the display. If the plugin only needs the password at submission, avoid subscribing to field events or form changes.
To keep the password masked, set `visibilityToggle=False` from the first render. If the user has revealed the password and the field stays mounted, hiding the toggle leaves the password visible.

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
On mount, the draft starts with `value` or `defaultValue`, in that order. In retained views, pass `value` to
synchronize the field on redraw. A rejected frame preserves the current input. Disabled, read-only and disconnected inputs do not send changes.

The `ui.press_enter` handler receives `{value}` with the current draft when Enter is pressed, including an empty string.
Bind it independently of change; an input can declare Enter alone. Enter used to confirm composition does not submit.
Page and AgentServer plugins can bind `ui.press_enter` on read-only Input, Input.Password and TextArea fields to receive the current value.
Unbound, disabled or disconnected fields send no Enter event. Each event is sent without waiting for prior receipts.

Bind `"ui.click": {"id": "city.inspect"}` to receive input clicks with the current draft as `{value}`.
Read-only inputs allow clicks. Disabled or disconnected inputs do not send them; unbound clicks keep the default input behavior.

Page and AgentServer plugins can set `maxLength` on Input, Input.Password and TextArea. Lowering the limit to 500 preserves an existing
600-character value. Users can shorten it gradually. The plugin receives the full text on each change and decides
whether to check the length when saving. Protocol byte limits still apply.

This example uses `TextArea` for a multiline description. The plugin chooses the row count and length limit. For content-based height, replace `rows` with `"autoSize": {"minRows": 3, "maxRows": 6}`.

```python
RenderNode(
    "TextArea",
    {
        "value": description,
        "placeholder": {"zh": "请输入描述", "en": "Enter a description"},
        "rows": 3,
        "maxLength": 500,
        "showCount": True,
        "allowClear": True,
    },
    events={"ui.change": {"id": "description.edit"}},
)
```

Enter inserts a newline only in editable fields. Read the complete text, including line breaks, from `ui.change` in `data.value`.
Update the draft for saving when `data.isComposing` is false. Bind change separately on the name Input and
description TextArea. Pass the draft back on redraw and restore the original values when reopening after cancellation.
A regular save button in a custom footer sends an empty object. Read both fields from the plugin draft in its
`ui.click` handler. For validation across fields, see the form example below.

Page plugins and AgentServer plugins can use Checkbox. Omit `label` to show just the checkbox. This AgentServer example includes a label.

```python
RenderNode(
    "Checkbox",
    {"label": {"zh": "选项", "en": "Option"}, "checked": False},
    events={"ui.change": {"id": "option.change"}},
)
```

Click the label or focus the checkbox and press Space to send the new boolean in `data.checked`.
When the plugin supplies `checked`, it must render again with the new value to update the check mark.
Page plugins should render the current value each time they receive `ui.ready`. Omit `checked` to let AntD manage
the state for the lifetime of the mounted control. Set `disabled=True` to disable it. Omit `events` to skip notifications.

Both page and AgentServer plugins can use `Box.style`. AgentServer accepts only the [allowed Box style fields](../../resources/extensions_v2/webui/components/box.json).
The list fills the available width up to 640 pixels and scrolls vertically when its content exceeds 180 pixels.
Place actions that should remain visible outside this Box.

```json
{
  "component": "Box",
  "props": {
    "direction": "column",
    "style": { "width": "100%", "maxWidth": 640, "marginInline": "auto", "padding": 12, "maxHeight": 180, "overflowY": "auto" }
  }
}
```

Plugins can migrate one property at a time. With a top-level `width` of 400 and a `style.width` of 300, the width is 300.
Host styles take precedence over both. Supply the image URL in `style.backgroundImage` and set scaling with `style.backgroundSize`.
Keep `visibleFrom` at the top level. For predictable updates, use either a shorthand or its individual properties
consistently. For example, set all four padding sides separately if they change independently.
See [S_17 section 4.1](../docs/specs/S_17_webui-component-props.md#41-box) for the mapping.

Page and AgentServer plugins can use `Popover`. Put the trigger button in the node's `children`.
Use a string, a localized text object or a list of components for `content`. In this example, click More to open,
then click More again or click outside to close. The default trigger is hover.

```python
RenderNode(
    "Popover",
    {
        "trigger": "click",
        "placement": "rightBottom",
        "title": {"zh": "操作", "en": "Actions"},
        "content": [
            RenderNode("Text", {"value": {"zh": "选择操作", "en": "Choose an action"}}),
            RenderNode(
                "Button",
                {"value": {"zh": "编辑", "en": "Edit"}},
                events={"ui.click": {"id": "item.edit"}},
            ),
        ],
    },
    children=(RenderNode("Button", {"value": {"zh": "更多", "en": "More"}}),),
)
```

To refresh the list on opening or close it after a selection, supply `open` in `props` and bind
`"events": {"ui.change": {"id": "menu.toggle"}}` on the Popover node. In the `menu.toggle` handler, read
`data.open`, refresh the content when opening and render with the requested value. In `item.edit`, you can set
`open` to false and open a sibling Modal in the same render. When you omit `open`, `defaultOpen` only sets the
initial state. Replacing the sidebar tree resets this state.

The plugin controls the visibility of the trigger and the popover. To hide both, set `open` to false in the
same render that hides the trigger, or remove the entire Popover node. Hiding the outer Box with CSS alone
can leave the popover visible. On a page that keeps components mounted, set
`destroyOnHidden: true` on the Popover to remove an expanded Dropdown along with the content when the plugin
closes the Popover programmatically.

Page and AgentServer plugins can show a `Modal` by setting `open` to true. Supply an optional localized
`title` and put the body in the node's `children`. The default buttons follow the interface language.
OK triggers `ui.ok`. Cancel, the close button, a mask click and Escape trigger `ui.cancel`. Both send empty
`data` objects. To close the dialog, render again with `open` set to false or remove the node.
Without a cancel handler, even the close button leaves the dialog open. In `application.entry`, provide a clickable
way to close the dialog because the entry intercepts keyboard events before Escape can reach AntD.

Omit `footer` for the default buttons and use `okText` and `cancelText` for localized labels.
`confirmLoading` also blocks cancellation. To keep cancellation available, set only `okButtonProps.loading`.
Use `null` in a page plugin or `None` in Python to remove the footer. To replace the default buttons, pass
a list of component nodes in `props.footer`. Each custom Button sends its own `ui.click` without an extra
`ui.ok` or `ui.cancel` from the Modal.

To confirm before discarding edits, keep the draft from Input's `ui.change` and show a second Modal.
In slots that rebuild the tree, pass the latest draft back as the Input's `value` on each render.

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

A Select can bind selection, search and clear actions together. For long options, set `popupMatchSelectWidth` to a pixel width or use `False` to let the popup expand to fit its content and disable virtual scrolling.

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

These actions send `{value}`, `{searchValue}` and `{}` respectively. Each binding is optional.
In multiple mode, select still sends the single option just selected. Bind `"ui.change": {"id": "city.change"}`
to receive the entire selection as `{value}`, including deselection and clearing. Single selection uses a string or number,
or null after clearing; multiple/tags mode uses an array.
value takes precedence over defaultValue; a valid replace reinitializes selection. Disabled or disconnected selects cannot be used.

Prefer small/medium/large component sizes; sm/md/lg remain aliases. Switch/Card support small/medium only,
and Avatar uses `src` and also accepts default and numeric pixel sizes.
Text style props follow Ant Design `Typography.Text` (`type`, `strong`, `italic`, `underline`, `delete`, `code`, `mark`, `keyboard`, `disabled`, `ellipsis`); Button style props follow Ant Design `Button` (`type`, `color`, `variant`, `shape`, `size`, `danger`, `ghost`, `disabled`, `block`, `loading`, `href`, `target`, `icon`, `iconPlacement`, `aria-label`): `color` accepts the 13 preset colors, `loading` accepts a boolean or `{delay}`, `href` is validated as HTTP(S) or relative, and `target` requires `href`. Icon-only buttons require a nonempty `aria-label`.
Avatar accepts text through props.children and native style.backgroundColor/color/fontSize. For AgentServer, colors use 3-, 4-, 6- or 8-digit hexadecimal notation; fontSize is numeric from 1 to 4096 pixels and gap from 0 to 4096. AntD handles image priority and text after image failure. Empty avatars are allowed, name is rejected, and the host does not derive initials or colors.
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
nodes only accept catalog components. Declare interactions through `events`. See
[S_17, section 5](../docs/specs/S_17_webui-component-props.md) for each component's events and data.
Handlers read event data from `payload["data"]`; action declarations are no longer supported.
Downstream frames use schema_version=1.

`application.entry` uses application scope and the current Web connection, without a session. It mounts on first visit and stores a browser visit marker after ready is accepted; later refreshes skip it. Clear or failure closes the entry. `application.sidebar.footer`, `application.menu`, `application.menu.main`, `task.function` and `task.function.main` also use application scope. Menu and task navigation and their pages work in an empty conversation and retain their instances across session changes. `application.menu` accepts only the declarative `MenuItem` root and shares a single `ApplicationMenuProvider` subscription and `ApplicationSidebar` view across personal mode (`SessionSidebar`) and JiuwenMate team mode (`JiuwenMateRail`), so switching modes does not emit extra `ui.ready` events. `MenuItem` supports optional `appModes` (`"personal"` / `"team"`, defaults to both), `visible` (default `true`; when `false`, acts as a policy-only entry with no button or display receipt, allowing `title`/`icon` to be omitted while still validating any provided values, and requiring at least one effective `menuPolicy` field), `order`, `disabled`, `opensMainPage`, `menuPolicy`, `extra`, and `ui.click`. `menuPolicy` supports `enableOverflow`, `maxVisible`, `orderOverrides` (`[{ builtin, order }]`), `visibilityOverrides` (`[{ builtin, visible }]`), and `priority`; each override array enforces its own uniqueness and non-empty, trimmed, ≤ 200 UTF-8 byte `builtin` keys (excluding `__proto__`, `constructor`, `prototype`). Overflow folding is disabled by default (`enableOverflow=false`), conflicts resolve by descending `priority` (ties break by ascending `(packageId, instanceKey, entry.key)`), and disconnected instances only skip `visible: false` hide overrides while keeping `visible: true` overrides. Opening a main page checks host unsaved-change guards first (cancelling suppresses `ui.click`); when all items are hidden by policy, the rail offers a temporary "Restore default menu" action for the current mount. Handlers for application-scoped slots receive `ops.session_context = None` and should pass `session_id=""` (or reuse `request.target.session_id`) without `scope="session"`; legacy `application.menu` plugins that rely on `ops.session_context`, specify `scope="session"`, or send a `Button` tree must migrate and reload. Session slots require a real conversation. The settings slot also accepts explicit application scope.
See [F_07](../docs/features/F_07_ui-contributions.md) for file components, request validation and acknowledgements.

## Chat input mode menu

Personal WebSocket sessions in Work and Code accept extra options in Cluster and Agent modes. Page and AgentServer plugins can declare a `web.slot.contribution` in `ui.items` with `slot: "conversation.input.mode.menu"`, `scope: "application"` and `renderer.kind: "webui-tree"`. On `ui.ready`, submit this root with `ops.ui.render` to place the option between Cluster and Agent.

```json
{
  "component": "SelectItem",
  "props": {
    "label": { "zh": "分析", "en": "Analyze" },
    "value": "analyze",
    "icon": "database",
    "order": 150
  },
  "events": { "ui.change": { "id": "analysis.selection" } }
}
```

The host preserves the plugin's supplied `value`. Plugins that depend on unique values must coordinate them. On selection or preference restoration, read `{value, option}` from `event.input.data` on the page or `event.event_input.payload["data"]` on AgentServer. For Analyze, `value` is `"analyze"` and `option` contains the public properties above. When the user switches to Agent, the previous item receives `value: "agent"` and the native option. Choosing the current item again sends no notification.

The native executor stays unchanged when a plugin item is selected. Page plugins may [set and remove dynamic parameters](#add-dynamic-parameters-to-native-rpcs). Application bindings can affect several sessions in the same page. Clear plugin state before hiding or disabling an option. Sending does not wait for asynchronous plugin handlers.

## Save a draft and submit a form in a modal

Page and AgentServer plugins can combine Form, Button and Modal. Omit the Form event binding for submit-only flows.
This AgentServer example also supports drafts and a prompt before discarding edits, so it subscribes to `ui.values_change`.

```python
initial = {"title": "", "notes": ""}
form = RenderNode(
    "Form",
    {"id": "editor", "initialValues": initial},
    children=(
        RenderNode(
            "Form.Item",
            {"name": "title", "label": {"zh": "标题", "en": "Title"}, "rules": [{"required": True}]},
            children=(RenderNode("Input"),),
        ),
        RenderNode("Form.Item", {"name": "notes"}, children=(RenderNode("TextArea"),)),
    ),
    events={"ui.values_change": {"id": "edit"}},
)
footer = [
    RenderNode(
        "Button",
        {"value": {"zh": "保存草稿", "en": "Save draft"}, "htmlType": "button"},
        events={"ui.click": {"id": "draft"}},
    ),
    RenderNode(
        "Button",
        {"value": {"zh": "提交", "en": "Submit"}, "form": "editor", "htmlType": "submit"},
        events={"ui.click": {"id": "publish"}},
    ),
]
dialog = RenderNode("Modal", {"open": True, "footer": footer}, (form,), events={"ui.cancel": {"id": "close"}})
```

- Keep the last saved values and the current draft per instance, starting from the same initial values. On `edit`, update the draft from `data.allValues` without rendering on every keystroke. For a single field, bind its own `ui.change` instead.
- **Save draft** sends `draft` with `{}`. Save the draft even when the title is empty. **Submit** and Enter in the title field send `publish` only after AntD validation succeeds. Its `data` contains the title and notes directly. Enter in the notes field inserts a newline.
- The close icon sends `close` with `{}`. Close immediately if the draft matches the saved values. Otherwise, ask for confirmation. To continue editing, render the form with the draft as `initialValues`.
- A reset button's `ui.click` only reports the click. An external button can still send this event while the form is in an inactive tab, even though the form blocks the reset. If the click handler restores the draft to its initial values, enable the reset button only while the target form is mounted and active.
- Keep a copy of the submitted values and update the saved values on success. On failure, keep the draft and use the field's `validateStatus` and `help` to show the error. Replacing the view initializes the form again.

A form change subscription sends every field on each edit, including password fields. Bind just the submit button on login forms. Remote handlers should account for delivery order. Ordinary buttons and cancel events carry no field values.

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

### 1. Create two files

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

In the [slot catalog](../../resources/extensions_v2/webui/slots.json), `id` identifies a slot and `scopes` lists the scopes it accepts. The sidebar footer `application.sidebar.footer` uses `application`. The area above the composer `conversation.input.above` uses `session` and mounts in an existing conversation. `rootComponents` lists the allowed root components where applicable, `strictRoot` requires a listed root type, and `declarationOnly` marks a slot that receives declarations. See [S_17](../docs/specs/S_17_webui-component-props.md) for components and events.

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
| `Unknown WebUI frontend field` | Use `entry` and optional `services` under `frontend`. |
| `WebUI asset is missing or has an unsupported format` | Confirm that the entry exists under `assets/`, ends in `.js` or `.mjs`, and matches the exact path and case. |
| `Unsupported WebUI contributions` | Use the number `1` for `ui.apiVersion` and an array for `ui.items`. |
| `Invalid WebUI slot contribution`, `Invalid WebUI slot scope` | Check `type: "web.slot.contribution"`, the slot ID and its `scope`. |
| `Invalid WebUI slot renderer`, `settings items require the webui-tree renderer` | Add `renderer: { "kind": "webui-tree" }` to views and settings items. Omit `renderer` from menus and sections. |
| `invalid settings location` | Check the `location` of the menu, section or item. Reference a parent declared by a plugin as `package ID::declaration ID`. |
| `zip must contain manifest.json at its root or below one or two unambiguous wrapper directories` | Use the command above and check that the package root includes `manifest.json`. |

If a control is missing after installation, check that its slot is mounted. The console error `Invalid WebUI ready registration` indicates a `viewId` that does not match a view or settings item ID in the manifest.

Use `application.appearance` in the slot catalog for appearance declarations. This example focuses on page interaction. Other available operations are listed in the [page host types](../../channels/web/frontend/src/features/webuiExtensionsV2/extensionSdkTypes.ts).

### Workspace appearance and conversation list icons

Declare `theme` on `application.appearance` and `badge` on `conversation.list.item.suffix` with session scope. Use `conversation.list.item.prefix` for a leading icon. This example adds an icon after the title of each team conversation.

```js
registrar.view('theme', {});
registrar.registerEventHandler('ui.ready', (_, ops) => ops.appearance.apply({
  colors: { surfaces: { sidebar: { backgroundImage: 'linear-gradient(90deg, #eef2ff, #fff)' } } },
  identity: { name: '' },
  welcome: { default: { zh: '欢迎回来', en: 'Welcome back' } },
  teamMemberAvatars: [{ role: 'leader', default: ops.assets.url('assets/leader.svg') }],
}), { viewId: 'theme' });

registrar.view('badge', {});
registrar.registerEventHandler('ui.ready', ({ input }, ops) => {
  if (input.session?.mode !== 'team') return;
  return ops.ui.render({ root: { component: 'Icon', props: { name: 'check' } } });
}, { viewId: 'badge' });
```

Bundle `assets/leader.svg` with the plugin and resolve it through `ops.assets.url`. An exact member ID overrides the leader role. List views receive a row summary instead of session WebSocket events. Each changed summary triggers a new `ui.ready`. Return without rendering to leave the position empty. See the [page composition contract](../../channels/web/frontend/src/features/webui/docs/specs/S_03_page-composition.md#会话列表标题).

### Fill the message input in a new conversation

Declare a draft view in `ui.items`. Use `conversation.input.below` below the composer, `conversation.input.model.before` left of the model selector, or `conversation.input.footer.actions` at the end of the work context bar. The latter mounts only when the bar is shown.

```json
{
  "type": "web.slot.contribution",
  "id": "outline",
  "slot": "conversation.input.below",
  "scope": "draft",
  "renderer": { "kind": "webui-tree" }
}
```

Add these handlers to `register(registrar)`. The button fills the message input. The user can edit and send the message.

```js
registrar.registerEventHandler('ui.ready', (_, ops) => ops.ui.render({
  root: {
    component: 'Button',
    props: { value: { zh: '列提纲', en: 'Outline' } },
    events: { 'ui.click': { id: 'fill-outline' } },
  },
}), { viewId: 'outline' });
registrar.registerEventHandler('ui.click', (_, ops) =>
  ops.conversationInput.setDraft(ops.page.locale === 'zh' ? '请列出提纲：' : 'Outline this topic: '),
  { actionId: 'fill-outline' });
```

Draft views have `ops.page.scope` set to `draft`, no session ID and no session event subscriptions. After a work mode change, read `ops.page.workMode` in the new `ui.ready` handler.
Only a draft view in `conversation.input.below` or `conversation.input.model.before` can call `setDraft`. It replaces all input with plain text, clears the selected skills and keeps attachments. The call has no effect if the editor is absent. Expired calls are rejected. A successful send clears any text written while that send was pending.

### Subscribe to WebSocket events for the current session

Add this code inside the example's `register` function. The manifest declares `conversation` as a session view. Keep its `ui.ready` registration. To leave the view empty until an event arrives, use an empty ready handler. The subscription starts when initialization succeeds and survives both clearing and replacing the content.

```js
registrar.registerWsEventHandler(
  'chat.usage_summary',
  async (frame, ops) => {
    const total = frame.payload.usage?.total_tokens;
    if (!Number.isSafeInteger(total) || total < 0) return;
    await ops.ui.render({
      root: {
        component: 'Text',
        props: { value: { zh: `本轮用量：${total} token`, en: `This turn used ${total} tokens` } },
      },
    });
  },
  { viewId: 'conversation' },
);
```

Register each event name once per view. Names match exactly, so a typo never triggers the handler. Supply only `viewId`. The mounted view determines the session. The read-only frame retains the fields parsed by the Web Client. In this example the plugin checks whether the frame contains usage for the turn.

When the same view is mounted more than once in a session, every active instance in a general session slot receives matching events. For reply-bound and error-bound slots (`message.assistant.meta`, `conversation.turn.footer.actions`, `conversation.session.content.after`, `message.error.actions`), the host filters frames by matching the frame's request ID (`payload.output_order.request_id`, `payload.request_id`, or `payload.input_request_id`) against `ops.page.instanceKey` before dispatch: only the matching turn's instance receives the event, and frames without a request ID or belonging to another turn are skipped.

For general session slots, if an event carries `payload.request_id`, you can still check it at the start of the handler:

```js
if (frame.payload.request_id !== ops.page.instanceKey) return;
```

Handlers start in Web Client dispatch order without waiting for earlier calls. Async results may arrive out of order. The plugin decides what to display. The same view permissions apply to `ops`. Await writes inside the handler and use `ops.page.signal` to cancel async work. Returning from a handler, switching sessions, disconnecting, unloading or replacing the plugin revokes the old call's write access.

The Web Client manages sign-in. When an account switch triggers a reconnect, the client discards pending plugin events from the old connection and revokes write access for its running handlers. Mounted views continue to receive events for their current session on the new connection.

### List and reveal the questions of a conversation

A session view in the right workspace can read the questions the user asked in the current conversation and ask the host to bring the chat timeline to one of them. Declare a session view for the `conversation.panel.right` slot in `ui.items`, with `Panel` or `Iframe` as its root:

```json
{
  "type": "web.slot.contribution",
  "id": "navigator",
  "slot": "conversation.panel.right",
  "scope": "session",
  "renderer": { "kind": "webui-tree" }
}
```

Add these handlers to `register(registrar)`. `ui.ready` reads the questions and draws the list; clicking a row hands its `key` back to the host:

```js
registrar.registerEventHandler('ui.ready', async (_event, ops) => {
  const queries = await ops.conversation.queries();
  await ops.ui.render({ root: {
    component: 'Panel',
    props: { title: ops.page.locale === 'zh' ? '提问' : 'Questions' },
    children: queries.map((query) => ({
      component: 'Button',
      props: { type: 'text', block: true, value: query.text },
      events: { 'ui.click': { id: 'reveal', args: { key: query.key } } },
    })),
  } });
}, { viewId: 'navigator' });

registrar.registerEventHandler('ui.click', ({ input }, ops) =>
  ops.conversation.reveal(input.args.key), { actionId: 'reveal' });
```

- `await ops.conversation.queries()` returns every question loaded for the current conversation in time order, including earlier history that is not shown yet. Each item has `key` (the timeline row identity, passed back unchanged to reveal), `id`, `text` (a preview with whitespace folded, up to 120 characters), `timestamp`, an optional `historyBatchSeq` (the history batch it belongs to; absent for a live message), `attachments` (images and files sent with the message), `supplemental` (whether it supplemented a running task) and an optional `active` (`true` for the question at the current reading position). Slash-command output, automatic heartbeat turns, background requests from other conversations and results delivered by tools are not included.
- `await ops.conversation.reveal(key)` scrolls the timeline to the question and highlights it briefly; it resolves to `true` on success. When `key` is not a question of the current conversation it resolves to `false` and the viewport stays where it was; read the list again. When the question is in a history batch that is not shown yet, the host publishes the loaded history up to that batch first. It never requests more history from the server.
- Both calls act only on the conversation the view is shown in, which the host decides from the mount; a plugin cannot name another conversation. Application views, draft views and session views whose host does not provide the capability (for example the group chat workspace) reject with `WebUI operation is unavailable in the current context`; catch it and show an empty state. Do not let `ui.ready` throw because the questions cannot be read or there are none, or the host removes the content of the view.
- For a long list, spread the rows over several container nodes: a container accepts at most 100 `children`, and a tree at most 512 nodes.

When the questions of the current conversation change, the host notifies the view through the session event `conversation.queries`, subscribed like a session WebSocket event:

```js
registrar.registerWsEventHandler('conversation.queries', async (_frame, ops) => {
  const queries = await ops.conversation.queries(); // read again, then redraw
  await renderQuestions(ops, queries);
}, { viewId: 'navigator' });
```

The handler receives `{ type: 'event', event: 'conversation.queries', payload: { session_id, revision } }`; `revision` grows with every change of that conversation and can be compared to detect one. The host delivers the event itself when a question is added to the current conversation or a history batch is written. It does not travel over the WebSocket and does not depend on the connection; streaming reply text does not trigger it. Delivery starts once `ui.ready` has succeeded and ends when the view unmounts or the conversation changes.

When the reading position moves to another question the host delivers `conversation.current_query` with `{ session_id, key }`, where `key` is the row identity of that question or `null`. Read the list again to get the questions with `active`, for example to lengthen the dash of the current question:

```js
registrar.registerWsEventHandler('conversation.current_query', async (_frame, ops) => {
  await renderQuestions(ops, await ops.conversation.queries());
}, { viewId: 'navigator' });
```

### Style a page view

Add this declaration to the example's `register` function and keep its `ui.ready` handler. The optional `styleSheet` takes CSS text. A bundler can also import a CSS file as text.

```js
registrar.view('sidebar', {
  styleSheet: `
    .density { border-radius: 12px; }
    .density:hover:not(:disabled) { opacity: 0.85; }
    .density-label { font-weight: 500; }
  `,
});
```

Add `className: 'density'` and `classNames: { content: 'density-label' }` to the sidebar button props. Use `style` and `styles` for inline styles. See [S_17 section 2.1.1](../docs/specs/S_17_webui-component-props.md#211-组件样式与页内视图样式表) for each component's regions. When migrating, replace node-level `part` with a class name and update the selectors.

Instances of the target view and their popups share the stylesheet until the last instance is released. Relative URLs such as `url(assets/banner.png)` resolve from the package root and must reference published assets. Use the host font. Omit `fonts`, `@font-face` and `@import`. Choose positions and stacking order carefully to avoid covering other views.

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
- The scope of the calling view decides where an instance can be added. All views can address application slots in their package. Draft views can also address the current draft, and session views can address their own session. A plugin never changes instances of another package or another conversation.
- For the reply slots (`message.assistant.meta`, `conversation.turn.footer.actions`, `conversation.session.content.after`), `instanceKey` has to be the `requestId` of the corresponding turn in the conversation (`conversation.session.content.after` mounts as soon as the turn has its first reasoning, tool, or assistant output with a `requestId`). For the error slot (`message.error.actions`), `instanceKey` has to be the `requestId` of the failed turn in the conversation; the web client mounts that slot inside the error message of the turn, on its right; it mounts nothing when the error message carries no request id or in a static history preview. For `application.settings`, it has to be a settings item key this package declared. A reply id needs no query: when a view of a reply slot receives `ui.ready`, `ops.page.instanceKey` is the id of the turn that view is shown for.
- A request without `target` applies to the instance that received the call. `target` only names the instance a frame goes to; it does not decide how long an instance stays. `ops.page.viewId` and `ops.page.instanceKey` name that instance.
- `visibleWhen: { key, default }` ties the instance to a client preference, the same one `Switch` uses through `preference`. With the preference off, the instance is hidden and frees its display place while the instance and its latest frame are kept. With the preference on, the latest frame shows again.
- `clear` accepts `mode` and an optional `target` only. A request with a `root`, with a `visibleWhen`, with a `target` that has extra fields, or with a string `target` is refused, and every current frame stays as it was.
- A new instance needs a free display place in its slot. The application, current draft and each conversation have separate limits of 32 instances that page plugins added; the frame a view draws at the position its host gave it is not counted, whichever key the host used, hidden ones included. When no place is left, `await ops.ui.render(...)` rejects with `error.code` `SLOT_FULL` or `INSTANCE_LIMIT`. Updating or clearing an instance that exists is never limited. A record that only reports an error takes no place and makes room for a frame.
- The frame of a view itself, sent without a `target` or with the position its host gave the view, is never limited: while a backend frame holds the place, it waits behind, and it shows when the place is free. A backend frame is shown first.
- A place that frees brings no new `ui.ready`; the next notification comes when the position appears again.
- When the position of the target is not shown, for example while the settings page is closed or shows another item, `render` rejects with `error.code` `TARGET_UNMOUNTED`. Keep the instance in the plugin and submit it after the view received `ui.ready`. Frames of backend plugins are not subject to this; that difference is kept.
- An `ApplicationSurface` has to show a page published for its own package: either the assets the service published for the package, or a page published with the package in this page. The rule is the same for both kinds of plugin, and neither may show a page of another package.
- After an instance clears itself from its own handler, the host runs no further render of that call. To clear other instances as well, clear them first and itself last.

The records a plugin keeps live in the memory of the current page only, so its instances have to be added again after a reload. The host releases them when their conversation is deleted or their package is deactivated.

Page plugins handle their own business error messages. The event bus logs uncaught handler errors to the browser console, except for cancellations. A failed component action leaves the current view in place without a generic alert. If `ui.ready` fails, the host removes any content drawn at that view’s mounted address and leaves no error placeholder.

### Add dynamic parameters to native RPCs

An ordinary page plugin can set business values in a mounted session view's `ui.ready`, interaction or session frame handler. No service declaration, stored credentials or separate send action is required. This example works with the [server report plugin](../../../examples/extensions_v2/chat_params/README_EN.md). Replace the `ui.ready` registration for the `conversation` view inside the earlier example's `register` function.

```js
const report = ['extension_params', 'example.report'];
registrar.registerEventHandler('ui.ready', async (_, ops) => {
  await ops.requestParams.set('chat.send', report, { max_items: 3, include_summary: false });
}, { viewId: 'conversation' });
```

The next native message carries both fields in `params.extension_params['example.report']`. In a later interaction, use `set` on the same path to replace the object or `await ops.requestParams.delete('chat.send', report)` to clear it. The server may still supply defaults, change the values or deny the request.

| Path | Request field |
| --- | --- |
| `'a'` | `params.a` |
| `'a.b'` or `['a', 'b']` | `params.a.b` |
| `['a.b']` | `params['a.b']` |

For example, `await ops.requestParams.set('topic_starters.get', 'a.b', 1)` affects only that method. The Web Client reads the values at dispatch, including when it sends a queued message. WS preserves JSON types. HTTP uses the existing body or query mapping. GET encodes objects as JSON strings and omits `null`. Check each receiving method for support. Keep secrets out of these parameters because they may appear in URLs or be read by other plugins.

A session view affects only its session. An application view applies across sessions for the specified method. Bindings expire on unmount of the writing view or instance, package deactivation, disconnection or client context change. Reapply them from a new active handler if needed. Native fields take precedence. Paths owned by another plugin and overlapping parent and child paths are rejected. See the [host contract](../../../.agents/agent-docs/specs/jiuwenswarm/channels/web/S_01_webui_plugin_host.md#原生-rpc-的动态参数) for path and size limits.

### One-shot HTTP service requests

In the personal edition, an in-page plugin in the desktop window or a local browser can declare services under `frontend.services`. The plugin chooses the device host, credentials and timing. The host applies the package's current published declaration.

The following example shows the `frontend` section of `manifest.json`. For older manifests, rename `nativeServices` to `services` and rebuild the package. Do not specify both fields. Only HTTP services are supported.

```json
{
  "entry": "assets/index.js",
  "services": {
    "device": {
      "http": { "transport": "https", "port": 443, "routes": ["/health", "/api/"] },
      "requestBindings": [
        { "phase": "http", "in": "header", "name": "Authorization", "auth": "token", "path": "/api/" }
      ]
    }
  }
}
```

```js
const probe = await ops.services.request('device', { host, method: 'GET', path: '/health', auth: {} });
const result = await ops.services.request('device', {
  host, method: 'POST', path: '/api/action', auth: { token }, body: { action }, signal,
});
```

- An ESM entry is required. A package declares up to 16 services. Each HTTP target has an `http` or `https` transport, a port from 1 to 65535, and 1–32 path prefixes in `routes`. Each service can have up to 32 bindings. Only `http` and optional `requestBindings` are accepted per service. Bindings use `phase: "http"`.
- Supply a hostname or IP in `host`. Supported methods are GET, HEAD, POST, PUT, PATCH and DELETE. The path may include a query string. Prefix matching uses the decoded path. The optional body is JSON. Supply exactly the matching binding keys in `auth`, or `{}` if none match. Each nonempty string replaces the named `header`, `query` parameter or top-level field in a JSON object `body`. Bindings for the same destination field must use disjoint paths. Header names are case-insensitive. Host, Cookie, transport and proxy headers are reserved. Keep credentials out of logs and error messages.
- Await the result inside a mounted view handler, including a pre-workspace entry. Public messages do not inherit this permission. Pass an optional `AbortSignal` to cancel the wait. Returning from the handler, unmounting the view, leaving the entry for the workspace or retiring the activation invalidates outstanding results. Cancellation cannot undo an operation already received by the service. The host never retries it.
- The result is `{status, body}`, including upstream statuses such as 401 and 404. The body is parsed JSON, plain text for non-JSON content, or `null` for an empty response. The host does not follow redirects or relay browser cookies or upstream response headers. The Web access layer reports policy violations as `NATIVE_SERVICE_DENIED` and unreachable services as `NATIVE_SERVICE_UNAVAILABLE`. Same-origin plugins share the page's trust boundary. Package identity and activation identify the current publication.

### Startup, identity and workspace entry

A resource-only WebUI package can omit `frontend` and declare a nonempty top-level `appearance`. Asset paths start with `assets/`. Interactive contributions still require an ESM entry. Each dynamic part replaces the same package's static default until withdrawn. Settings views may call `ops.appearance.apply` while the package's `application.appearance` is mounted.

Preparation of `application.appearance` and `application.background` starts as soon as workspace entry is allowed, without waiting for configuration. The full load uses the release verified at entry unless a newer one supersedes it. Independent packages prepare in parallel. A consumer module runs only after its dependencies register successfully. Stages of one release share import and registration results, including failures, for the same activation. Failed packages and their unavailable dependents no longer supply static appearance. This does not invalidate resource-only packages or declarations still loading.

Local first-screen preparation runs alongside the intro and waits at most three seconds. An empty release or ordinary menus without a look add no wait for a service appearance receipt. Warmup and opening share the current images' decodes and ignore replaced images. Background views open in view order, not download order. Service frames retain priority; page instances retain their first-registration order. Only the selected media's first picture, poster or definitive failure matters, not hidden backgrounds' receipts. Clearing a frame or replacing a source reevaluates readiness. Expiry does not cancel valid late contributions or let a late page background displace the displayed page instance.

Static `appearance.identity.name` accepts `{zh, en}` or a legacy string. An empty string hides the name. Dynamic `ops.appearance.apply` still takes a single string. Each name is limited to 32 Unicode code points. Identity also accepts `logo`, `favicon`, `sidebarLogo` and a silent `splash` waiting screen with `kind` (`image` or `html`), `src`, optional `poster`, `layout` (`center` or `viewport`) and `label: {zh, en}`. Missing display values come from the host. Each asset retains its original owner. The waiting screen remains until the next page, media frame or poster is visible.

Static `identity.appIcon` may declare ICNS, ICO and PNG assets for `macos`, `windows` and `linux`. WorkSwarm validates the assets and ships its own application name and system icons. Distributors own custom install identifiers, system icons, data directories and the native first-launch screen. See [built-in system plugins](../../../docs/en/extension/BuiltInSystemPlugins.md) for packaging WebUI plugins.

An `application.entry` contribution uses an overlay by default. A WebUI contribution can set `entryMode: "beforeWorkspace"`. Exactly one candidate is required. Returning from the first `ui.ready` without a frame, a clear request or an entry decision counts as an initialization failure and opens the native workspace. The waiting screen stays visible until the first entry frame. The host offers a retry if the view clears itself, initialization times out, the current entry request is cancelled or the publication cannot be verified. There is no business timeout on a displayed sign-in form.

Only the mounted entry's `ui.ready` and directed interaction handlers may call `await ops.workspace.enter()`. When the host verifies the current publication, mount and activation including dependencies, it immediately accepts entry and expires entry Ops. A later exception or a stalled handler cannot reverse that decision. Keep the business decision in the current activation and persist it from an authorized workspace view's `ui.ready`. On sign-out, clear plugin state first and call `ops.page.reload({path: "/chat/new"})` during a live directed `ui.click` or `ui.select` action. The host adds the deployment prefix. Public messages, background work and expired bindings cannot reload the page.

The entry and intro load shared dependencies once, with the entry taking priority. Once the entry module loads successfully, intro-only modules have a separate 1.5-second loading window. This does not count against the entry’s 15-second limit. A slow intro cannot invalidate a ready entry. Independent packages can open while the import continues. Its ordinary views and dependent packages can register once it resolves, provided the activation is still current. A late result never replays the intro or revives a retired activation.

Declare `startup: [{id: "intro", src: "assets/boot/index.html", policy: "daily"}]` alongside `splash` on an `application.splash` contribution. Optional `audio` and `poster` must belong to the same package. Call `await ops.splash.select({intent: "select", id: "intro", enabled: true, sound: false, volume: 0.6})` from a directed user action. Use `intent: "restore"` during initialization to preserve any existing active choice. Volume ranges from 0 to 1 and defaults to 1. Optional `policy` is `session`, `daily` or `version`. A return value of `true` means accepted, `false` means conflict. Validation and storage errors reject the call. Keep the previous settings and offer retry on failure. Use `id: null` to withdraw your intro. Use `enabled: false` to keep the selection but disable automatic playback. The browser host stores the provider, activation, option ID and enabled state per origin. Store theme, sound, volume and frequency in the plugin. Its intro view decides whether and what to play during `ui.ready`. The desktop main process retains the parameters needed for offline playback. Removal, deactivation and replacement invalidate the previous activation.

Desktop HTML reads `context.role` (`splash` or `background`), `context.muted`, `context.volume`, locale and reduced motion from the MediaSurface `start` message. Do not duplicate a host-managed audio track. Browser plugins still submit media in `ui.ready`. Desktop storage migrates a legacy key visible at the current origin on first read, removes the old copy only after a successful write, and records deletion to prevent recovery of stale copies.

HTML pages inside a package (the waiting screen, `startup` intros and media pages with `kind: "html"`) may run scripts but cannot make network requests. Their scripts, styles, images, fonts and media must come from the same package directory; images may also use `data:` URLs. Nested frames, workers and `blob:` URLs are not available.

### When page plugin changes appear

The workspace loads ordinary page plugins after receiving the initial service configuration. If loading fails, users can retry just the plugins without losing the current page or draft. Render views when they receive `ui.ready`.

Each launch automatically attempts at most one `application.splash`. The host prefers the selected provider. Otherwise it selects the first WebUI declaration in ascending order of `order`, package ID and view ID, then registers its package and dependencies early. The workspace reuses those registrations and exposes the remaining views and settings only after configuration. If no WebUI splash is declared, the first enabled Gateway provider in the effective order is selected. Failure, skipping, or timeout ends the attempt. Manual previews and theme layering are unchanged.

After a user installs, enables, disables, reloads, or uninstalls a plugin in My Extensions, the current window checks the published index and applies any changes on the same page. Mounted views are retained when the publication is unchanged.

When you uninstall a version and switch to another, the workspace removes the original only after it confirms that the replacement is active. If another plugin still needs the version you want to disable or remove, the message identifies which plugin to disable first. When you restore a system plugin snapshot, the host checks dependencies again and publishes the restored selection. Open pages update when they reconnect.

New WebUI plugins are enabled by default. The host saves the user's choice in the installation record, so `manifest.json` needs no `enable` field. Dependencies must belong to the `webui` domain. At startup, installation, or reactivation, the [conflict dialog](../docs/designs/system-plugin-conflict-detection.md) reports incompatible host versions, missing or disabled dependencies, dependency version mismatches, and cycles. If you disable a plugin, you must enable it again after fixing the dependency. If you discard a conflicting upgrade, the previous version keeps running.

Before installing a marketplace package or switching to an installed copy, the host checks the ID and version in the manifest against the selection. A mismatch stops the entire batch. Once the checks pass, the host publishes dependencies first and returns results in request order.

The host waits in the background only when a selected, compatible dependency is still loading. Once publication succeeds, WebSocket windows that have signaled readiness automatically read the index again on the same page. Other windows check when the user enters another workspace section or reopens the app.

Enterprise Edition skips WebUI plugins and still checks backend plugins. It preserves WebUI installation records and unfinished operations for review when you switch back to Personal Edition.

When the full index confirms that a plugin has been disabled or uninstalled, the browser immediately stops sending it events. If several packages leave together, the browser unregisters consumers before their dependencies. Running handlers can finish cleanup, but their old `ops` can no longer update the page or write to storage. Use `ops.page.signal` to cancel pending work. Re-enabling the plugin does not restore access for old handlers.

### Page plugin local storage

Page handlers use `ops.localStorage.get(key)`, `set(key, value)`, and `delete(key)` asynchronously. Browsers isolate storage by origin. Desktop storage follows the data root across port changes. Keep credentials out of this store. Every view of an active package shares its keys in the current browser, including when no Gateway is connected. An absent key returns `undefined`; a stored JSON `null` returns `null`. The last successful write wins and failures reject the Promise. Keys are nonblank strings of at most 128 UTF-8 bytes. JSON values are limited to 64 KiB and a nesting depth of 8. The host determines ownership from the active package. Gateway plugins retain their separate package and Gateway instance scope and queue commands with `ops.client.local_storage.set/delete`.

Page plugins can declare menus, sections and items in `application.settings`. The host composes the catalog and mounts the owning plugin. The plugin handles control events and decides how to persist values. See [S_18 settings locations](../docs/specs/S_18_settings-location.md).

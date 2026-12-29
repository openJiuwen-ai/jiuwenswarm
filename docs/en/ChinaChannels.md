# China Channels

JiuwenSwarm supports integration with multiple Chinese chat platforms. Below are detailed configuration instructions for each channel.

## Xiaoyi

### 1. Set up an agent on the Xiaoyi Open Platform

#### Step 1. Create an agent in OpenClaw mode

1. Sign in to the [Xiaoyi Open Platform](https://developer.huawei.com/consumer/cn/hag/abilityportal/#/), select **Agent** in the sidebar, and click **新建Agent** (New Agent).
2. On **新建项目** (New Project), select **Agent**. Use the right arrow under **开发模式** (Development Mode) to find and select **OpenClaw模式** (OpenClaw mode).
3. Scroll down, enter the agent name and description, select an avatar, and complete any other required fields. Click **确认创建** (Confirm Creation). If you already have an OpenClaw-mode agent, open it from the list.

![Selecting OpenClaw mode when creating an agent](../assets/images/xiaoyi-portal-create.jpg)

#### Step 2. Create Web credentials

1. In the platform workspace, open **授权管理 → 凭证 → 新建凭证** (Authorization Management → Credentials → New Credential). If **编排 → OpenClaw基础配置** (Orchestration → OpenClaw Basic Configuration) says the agent has no credentials, you can also use the **点击新建凭证** link there.
2. Enter a key name, select **Web端（JS API）** under **服务平台** (Service Platform), and click **保存** (Save).
3. Copy and securely store the Key and security key from the confirmation window. Use them as `ak` and `sk` in JiuwenSwarm. In the agent editor, open **编排 → OpenClaw基础配置 → 配置channel** (Orchestration → OpenClaw Basic Configuration → Configure Channel) and use the configuration example’s `agentId` as `agent_id` in JiuwenSwarm.

![New credential link in the orchestration editor](../assets/images/xiaoyi-portal-editor.jpg)

![Credentials tab in Authorization Management](../assets/images/xiaoyi-portal-auth.jpg)

![Selecting Web (JS API) when creating credentials](../assets/images/xiaoyi-portal-new-key.jpg)

#### Step 3. Set up the test allowlist and publish

1. In the agent editor, open **测试白名单** (Test Allowlist). Click **新建用户组** (New User Group), enter the group name, and save.
2. In the group's row, click **管理用户 → 邀请用户** (Manage Users → Invite User). Enter the phone number or email address associated with the tester's Huawei account. Return to the list, enable the group in the **是否开启** column, and verify the test account has joined.
3. Set the greeting in **编排 → 开场对话** (Orchestration → Opening Dialogue) and save. Click **上架** (Publish) at the top right of the editor and follow the on-screen prompts to publish for on-device testing. For an agent already published for testing, use **重新发布** (Republish). Members of enabled test groups can find the agent in the Xiaoyi app's conversation list.

![New User Group button in the test allowlist](../assets/images/xiaoyi-portal-allowlist-table.jpg)

![Publish button at the top right of the agent editor](../assets/images/xiaoyi-portal-publish.jpg)

#### Step 4. Enable push notifications (optional)

1. On the agent's **编排** (Orchestration) page, open **触发器** (Triggers). Enable the trigger, enter its name, save, and note the trigger's `apiID`.
2. On the same page, open **变量** (Variables) and enable the `push_id` system variable in the variable editor.

`api_id` identifies the trigger. `push_id` identifies the push recipient. Push notifications use both.

### 2. Bind the Channel

#### Option A: Configure in WorkSwarm

1. Open **Settings** in the WorkSwarm sidebar and select **Channels**.
2. On the **Xiaoyi** card, click **Configure** to open **Register Xiaoyi Channel**.
3. Enter `ak`, `sk`, and `agent_id`. Streaming (`enable_streaming`) is on by default. To use Xiaoyi for scheduled task notifications, enter the trigger's `api_id` from the Xiaoyi Open Platform.
4. Click **Save** and check whether the Xiaoyi card shows the channel as enabled. If it is disabled, click **Enable**. For chat-only use, you can choose **Enable anyway** if prompted about the missing `api_id`.

![WorkSwarm Xiaoyi setup, with the Channels menu, Configure button, form, and Save button numbered](../assets/images/xiaoyi-workswarm-channel.jpg)

#### Option B: Edit config file

Edit `~/.jiuwenswarm/config/config.yaml`:

``````yaml
channels:
  xiaoyi:
    send_file_allowed: true
    apps:
      - name: Default Xiaoyi App
        mode: xiaoyi_channel
        ak: "<ak from platform>"
        sk: "<sk from platform>"
        api_id: "<trigger apiId>"
        push_id: "<trigger push_id (required when push notifications are enabled)>"
        agent_id: "<your agent id>"
        ws_url1: "<wss://ws-endpoint-1>"
        ws_url2: "<wss://ws-endpoint-2>"
        enable_streaming: true
        enabled: true
``````

#### Fields

| Field | Description |
|:------|:------------|
| `name` | App display name, used to distinguish multiple instances |
| `mode` | Channel mode, fixed value `xiaoyi_channel` |
| `ak` / `sk` | Huawei Xiaoyi platform credentials |
| `api_id` | Trigger API ID |
| `push_id` | Trigger Push ID (required when push notifications are enabled) |
| `agent_id` | Created Agent ID |
| `ws_url1` / `ws_url2` | Huawei WebSocket endpoints |
| `enable_streaming` | Enable streaming responses, default `true` |
| `enabled` | Enable this app instance, default `false` |

If the service is already running it will auto-reload; otherwise run `jiuwenswarm-start`.

### 3. Chat with the Agent

**Option 1:** Open the agent’s **编排** (Orchestration) page on the Xiaoyi Open Platform and send a test message through **调试与预览** (Debug and Preview) on the right.

**Option 2:** On a HarmonyOS terminal, open the Xiaoyi app, find the published agent, and chat directly

![Xiaoyi device chat](../assets/images/小艺终端对话.png)

---

## Feishu (Lark)

### 1. Create a Feishu Custom App

1. Visit [Feishu Open Platform](https://open.feishu.cn/) and sign in.

2. In the developer console, click **Create custom app**.

3. Fill in the app name, description, and upload an icon, then click **Create**.

   ![Feishu create app](../assets/images/feishu.png)

### 2. Add Bot Capability

1. In the app configuration page, select **Add capability** from the left sidebar.

2. Under **Bot**, click **Add**.

   ![Feishu add bot](../assets/images/feishu_add_robot.png)

### 3. Save App Credentials

1. Open the Feishu bot admin console.

2. Copy **App ID** and **App Secret** into JiuwenSwarm's Feishu channel, enable, and save.

   ![Feishu tokens](../assets/images/feishu_app_token.png)

   ![Feishu channel config](../assets/images/feishu_channel_config.png)

### 4. Configure Permissions

1. Select **Permission management** → **API permissions** from the left sidebar.

2. Search and enable the following key permissions (for sending and receiving messages):
   - `im:message:send`: Send messages as the app
   - `cardkit:card:write`: Create and update Feishu cards
   - `im:message.reactions:write_only`: Add or remove emoji reactions on messages
   - `im:message.p2p_msg:readonly`: Get private messages sent to the bot
   - `im:message.group_at_msg:readonly`: Receive group chat @bot message events
   - `im:resource`: Get and upload image or file resources
   - `contact:user.employee_id:readonly`: Get user ID information

![Feishu permissions](../assets/images/feishu_app_permission.png)

### 5. Configure Event Subscription (Receive Messages)

1. Select **Events & callbacks** from the left sidebar.

2. **Add events**:
   - `im.message.receive_v1` (receive message event)
   - `im.message.message_read_v1` (message read)

3. **Add callback**:
   - `card.action.trigger` (card interaction callback)

4. (Optional) **Configure encryption policy**: If encryption is enabled, save the **Encrypt Key**.

![Feishu events](../assets/images/feishu_app_events.png)

### 6. Publish the App

1. Select **Version management & release** from the left sidebar, click **Create version**.

2. Fill in the version number, update notes, and select the availability scope.

3. Submit for review. If the enterprise has review exemption enabled, the version goes live immediately.

4. Sign in to the Feishu app with the account that submitted the app to see the published chat bot.

![Feishu release](../assets/images/feishu_app_release.png)

### 7. Add Bot to a Group (Optional)

1. Open the Feishu client and enter the group where you want to add the bot.

2. Click **Group settings** → **Group bots** → **Add bot**, search for your app name and add it.

![Feishu group](../assets/images/feishu_chat.png)

### 8. Configure Feishu Channel

After starting the frontend service, open **Channels → Feishu**, enable it, and configure the **App ID** and **App Secret** saved in step 3.

Personal channels and team employee bindings require different Feishu App IDs. To move a bot between them, remove its existing configuration first.

### 9. Enable Group Digital Avatar (Optional)

After completing the basic Feishu bot setup, you can enable the digital avatar feature so the bot automatically replies in group chats on behalf of a designated user.

> In Feishu, the digital avatar responds when someone **@mentions the bot**, **@mentions the represented user**, or **mentions the user's name** in the message text.

#### Prerequisites

- Feishu bot has been created, published, and added to the target group (see step 7)

#### Configuration Steps

1. In the JiuwenSwarm channel management page, open the Feishu channel settings and enable the **`group_digital_avatar`** toggle. Configure **`my_user_id`** and **`bot_name`**.

   ![Feishu digital avatar toggle](../assets/images/feishu_group_avatar.png)

2. Set **`my_user_id`** (required): the Feishu `open_id` of the user this avatar represents. Obtain it as follows:
   - Log in to the Feishu API Debug Console, go to the [Send Message API](https://open.feishu.cn/document/server-docs/im-v1/message/create)
   - Set `receive_id_type` to **open_id**
   - Click **Quick Copy open_id**, select the target user in the popup, and the obtained open_id is the `my_user_id`

   ![Get Feishu open_id step 1](../assets/images/feishu_user_id_1.png)

   ![Get Feishu open_id step 2](../assets/images/feishu_user_id_2.png)

3. Set **`bot_name`**: the bot's display name in the group, used for @mention detection.

4. (Optional) Enable **`enable_memory`** for read-only memory access in group digital-avatar chats; disabling it blocks both reads and writes. With JiuwenMemory this also gates memory tools, automatic prefetch and automatic submissions before write queue admission. Ordinary single chats and normal team sessions keep their existing access.

5. **Configure tool / path permissions**: Pre-configure which tools are allowed and which paths are accessible.

   ![Feishu digital avatar permissions](../assets/images/feishu_group_avatar_permission.png)

The current channel form does not expose a separate `enable_memory` control. Update it through `channel.feishu.set_conf`, or stop the service, edit the Gateway configuration, and restart. The current Gateway defaults to `~/.jiuwenswarm/config/config-gateway.yaml`; with `JIUWENSWARM_DATA_DIR`, it uses `config/config-gateway.yaml` under that data root, unless a separate Gateway configuration directory is explicitly set.

Set `enable_memory: true` on the existing Feishu application for read-only group memory, preserving credentials and other fields. Editing Swarm’s `config.yaml` alone does not update Gateway channel configuration; the memory management page switch does not control this permission. The following `channels.feishu` section belongs to Gateway:

``````yaml
channels:
  feishu:
    send_file_allowed: true
    apps:
      - name: Default Feishu App
        app_id: "your App ID"
        app_secret: "your App Secret"
        encrypt_key: "event subscription encrypt key"
        verification_token: "event subscription token"
        allow_from: []
        enable_streaming: false
        enabled: true
        group_digital_avatar: true
        my_user_id: "ou_xxxx"
        bot_name: "bot name"
        enable_memory: false
        api_base: https://open.feishu.cn
``````

Tool permissions still belong to Swarm’s `config/config.yaml`:

``````yaml
permissions:
  owner_scopes:
    feishu:
      "ou_xxxx":
        defaults:
          "*": "allow"
        tools:
          bash:
            "*": "deny"
            patterns:
              "git status *": "allow"
              "git log *": "allow"
          write:
            "*": "deny"
  deny_guidance_message: "This tool is not authorized in digital avatar mode."
``````

#### Fields

| Field | Description |
|:------|:------------|
| `name` | App display name, used to distinguish multiple instances |
| `app_id` / `app_secret` | Feishu Open Platform credentials |
| `encrypt_key` | Event subscription encrypt key (optional) |
| `verification_token` | Event subscription verification token (optional) |
| `allow_from` | User whitelist; empty allows all users |
| `enable_streaming` | Enable streaming responses, default `false` |
| `enabled` | Enable this app instance, default `false` |
| `group_digital_avatar` | Enable group digital avatar |
| `my_user_id` | Represented user ID (ou_ prefix) |
| `bot_name` | Bot display name in groups (for @ mention detection) |
| `enable_memory` | Enable group chat memory |
| `api_base` | Feishu API domain; empty uses official default |

6\. The Feishu bot needs the following additional permissions:

   - `im:message.group_msg:readonly` - Retrieve all messages in the group
   - `contact:contact.base:readonly` - Retrieve basic contact information
   - `contact:user.base:readonly` - Retrieve basic user information
   - `im:message.p2p_msg:readonly` - Retrieve private messages sent to the bot

#### Fields

| Field | Description |
|:------|:------------|
| `group_digital_avatar` | Enable group digital avatar |
| `my_user_id` | **Required**: Feishu `open_id` of the represented user |
| `bot_name` | Bot display name in the group |
| `enable_memory` | Enable group chat memory |
| `owner_scopes` | Tool permissions scoped by `channel_id` + `user_id` |

### 10. Multiple Feishu Bots (`feishu_enterprise`)

Use `channels.feishu_enterprise` when one JiuwenSwarm instance must serve **multiple Feishu apps**.

Each bot is a separate channel; `channel_id` looks like `feishu_enterprise:<app_id>`.

Configure via `~/.jiuwenswarm/config/config.yaml`:

``````yaml
channels:
  feishu_enterprise:
    bot_a:
      app_id: "cli_xxx"
      app_secret: "xxx"
      encrypt_key: ""
      verification_token: ""
      allow_from: []
      enable_streaming: true
      chat_id: ""
      enabled: true
    bot_b:
      app_id: "cli_yyy"
      app_secret: "yyy"
      encrypt_key: ""
      verification_token: ""
      allow_from: []
      enable_streaming: true
      chat_id: ""
      enabled: true
``````

#### vs Single `feishu`

- `feishu`: single channel, `channel_id` is always `feishu`
- `feishu_enterprise`: multiple channels, each bot uses an independent `channel_id`
- In multi-bot scenarios, recent session information is tracked per bot

---

## DingTalk

### 1. Prerequisites

- Your account must be an **enterprise admin** or have **developer permissions**.
- The enterprise must have **DingTalk Developer Console** enabled.

### 2. Create an Internal App Bot

#### Step 1: Open the Developer Console

- Visit [https://open-dev.dingtalk.com](https://open-dev.dingtalk.com)
- After logging in, select **App development** → **Internal org apps** → **Create app**

![DingTalk start](../assets/images/dingding_start.png)

#### Step 2: Fill in App Information

- App name: e.g. `JiuwenSwarm`
- App type: **Bot**

![DingTalk create](../assets/images/dingding_create_app.png)

#### Step 3: Add Bot Capability

- After creation, open the app details page
- Click **Capabilities** → **Bot** → **Enable bot configuration**
- Fill in the bot name and intro

![DingTalk bot](../assets/images/dingding_robot_config.png)

#### Step 4: Configure Message Receiving Mode

Select **Stream mode** (WebSocket long connection) — no public IP required.

### 3. Configure Permissions

On the **Permission management** page, enable the following permissions as needed:
- Send DM/group messages: `qyapi_robot_sendmsg`
- Lookup user by mobile: `topapi_v2_user_getbymobile`
- Send interactive cards: `Card.Instance.Write`
- Streaming card updates: `Card.Streaming.Write`

### 4. Publish the App & Bot

#### Step 1: Save and Publish the Bot

- On the bot configuration page, click **Save**
- Return to the app homepage, click **Version management & release** → **Publish**
- Fill in the version number, update log, visibility scope, etc.

![DingTalk publish](../assets/images/dingding_robot_publish.png)

#### Step 2: Confirm Publishing

- Click **Confirm publish**
- Status changes to **Published** and the bot is ready to use

> 💡 After publishing, search the bot name in the DingTalk client to add it to group chats or DMs.

### 5. Configure DingTalk Channel

Copy **client_id** and **client_secret** from **Credentials & basic info** (config keys match DingTalk console naming, both lowercase).

In JiuwenSwarm, open **Channels → DingTalk**, enable it, and configure **client_id** and **client_secret**, then save.

A DingTalk Client ID can be used for a personal channel or a team employee binding. Remove the existing configuration before moving the bot.

![DingTalk channel](../assets/images/dingding_channel_enable.png)

#### Fields

| Field | Description |
|:------|:------------|
| `client_id` | DingTalk app credential Client ID |
| `client_secret` | DingTalk app credential Client Secret |
| `allow_from` | User whitelist, array format |
| `enabled` | Enable this channel |
| `send_file_allowed` | Allow sending files |
| `api_base` | v1.0 API domain, default `https://api.dingtalk.com` |
| `oapi_base` | Legacy media API domain, default `https://oapi.dingtalk.com` |

### 6. Authorize a DingTalk account for a team employee

After binding a DingTalk app to an employee, open that employee's DingTalk connection and choose **Authorize DingTalk account**. Swarm can download, verify, and cache the DingTalk CLI on x64 and ARM64 Windows, macOS, and Linux without Node.js. Initial setup requires access to the official DingTalk CLI release on Gitee or GitHub. If the download fails, check your network and try again.

---

## WeCom (WeChat Work)

### 1. Create a Bot in WeCom

1. Open the WeCom client, go to **Workbench** → **Smart bot**, click **Create bot** → **Manual creation**

   ![WeCom entry](../assets/images/wecom/1_企业微信创建机器人入口.png)

   ![WeCom manual](../assets/images/wecom/2_创建机器人.png)

   ![WeCom create form](../assets/images/wecom/3_手动创建.png)

2. On the creation page, select **API mode**

   ![WeCom API mode](../assets/images/wecom/4_API模式创建.png)

3. On the API configuration page, select **Long connection** as the connection method

   ![WeCom long connection](../assets/images/wecom/5_选择长连接.png)

4. After configuration, the page will automatically generate and display **Bot ID** and **Secret** — save these securely

### 2. Link JiuwenSwarm

1. In JiuwenSwarm, open **Channels** and select **WeCom**.

2. Enter the **botId** and **secret** saved in step 1, then click save.

   ![WeCom channel](../assets/images/wecom/6_频道.png)

   ![WeCom channel admin](../assets/images/wecom/7_频道管理.png)

### 3. Chat with the WeCom Bot

> ⚠️ **Note**: If you cannot find the bot after configuration, navigate to: Workbench → Smart bot → Details → Use → Send message.

![WeCom bot detail](../assets/images/wecom/8_机器人详情.png)

![WeCom bot use](../assets/images/wecom/9_使用机器人.png)

1. In WeCom, find the newly added bot, send a test message — receiving a reply means the connection is successful.

2. On mobile WeCom, send a test message — receiving a reply means the connection is successful.

![WeCom PC](../assets/images/wecom/10_客户端验证.png)

![WeCom mobile](../assets/images/wecom/11_手机端验证.png)

### 4. Enable Group Digital Avatar (Optional)

After completing the basic WeCom bot setup, you can enable the digital avatar feature.

> ⚠️ **Note**: In WeCom, group messages must **@mention the bot** for the bot to receive them.

#### Prerequisites

- WeCom bot has been created and linked to JiuwenSwarm
- Bot has been added to the target group

#### Configuration Steps

1. In the JiuwenSwarm channel management page, open the WeCom channel settings and enable the **`group_digital_avatar`** toggle. Before enabling the digital avatar, you need to have a private chat with the bot once; otherwise, an error `[AiBotSDK] [WARN] Reply ack error` will be reported.

   ![WeCom digital avatar toggle](../assets/images/wecom/14_group_avatar.png)

2. Set **`my_user_id`** (required): the WeCom account of the user this avatar represents. Obtain it as follows:
   - Open the [WeCom Admin Console](https://work.weixin.qq.com/wework_admin/login)
   - Go to **Contacts** → **Organization** → **Department** → **Member details**
   - The **Account** field shown on the page is the `my_user_id`

   ![Get WeCom user_id step 1](../assets/images/wecom/12_user_id_获取.png)

   ![Get WeCom user_id step 2](../assets/images/wecom/13_user_id_获取_2.png)

3. Set **`bot_name`** (optional): the bot's display name in the group.

4. (Optional) Enable **`enable_memory`** to let the bot read and search local memory files in group chats.

5. **Configure tool / path permissions**: Pre-configure which tools are allowed.

   ![WeCom digital avatar permissions](../assets/images/wecom/15_group_avatar_permission.png)

You can also configure via `~/.jiuwenswarm/config/config.yaml`:

``````yaml
channels:
  wecom:
    bot_id: "your Bot ID"
    secret: "your Secret"
    ws_url: "wss://openws.work.weixin.qq.com"
    allow_from: []
    enable_streaming: true
    send_thinking_message: false
    send_file_allowed: true
    enabled: true
    group_digital_avatar: true
    my_user_id: "account"
    bot_name: "bot name"
    enable_memory: false

permissions:
  owner_scopes:
    wecom:
      "account":
        defaults:
          "*": "allow"
        tools:
          bash:
            "*": "deny"
            patterns:
              "git status *": "allow"
              "git log *": "allow"
          write:
            "*": "deny"
  deny_guidance_message: "This tool is not authorized in digital avatar mode."
``````

#### Fields

| Field | Description |
|:------|:------------|
| `bot_id` | WeCom Smart bot Bot ID |
| `secret` | WeCom app Secret |
| `ws_url` | Long-connection endpoint, default `wss://openws.work.weixin.qq.com` |
| `allow_from` | User whitelist; empty allows all users |
| `enable_streaming` | Enable streaming responses, default `true` |
| `send_thinking_message` | Send thinking-message indicator, default `false` |
| `send_file_allowed` | Allow sending files |
| `enabled` | Enable this channel |
| `group_digital_avatar` | Enable group digital avatar |
| `my_user_id` | **Required when digital avatar is on**: WeCom account of the represented user |
| `bot_name` | Optional: bot display name in the group (for @ mention detection) |
| `enable_memory` | Enable group chat memory |
| `owner_scopes` | Tool permissions scoped by `channel_id` + `user_id` |

---

## Personal WeChat

### 1. Prerequisites

- You are an **Android** or **iOS** user
- You are a **HarmonyOS** user and don't mind using **Zhuoyitong**
- Due to current Personal WeChat limitations, scheduled tasks cannot be sent after a long period of inactivity

> 💡 **Tip**: After a user sends a message to ClawBot, the app can send up to **10** independent messages.

### 2. Android or iOS Setup

#### Step 1: Upgrade WeChat Version

In WeChat, go to **Me** → **Settings** → **About WeChat** → **Version Update**:
- iOS: upgrade to the latest version
- Android: upgrade to the latest version

![wechat_update](../assets/images/wechat_update.png)

#### Step 2: Scan QR Code to Connect

- Open the latest version of JiuwenSwarm frontend, click **Channels** → **WeChat**, enable the WeChat configuration and save. A **QR code** will appear.

![jiuwenswarm_enable_wechat](../assets/images/jiuwenswarm_enable_wechat.png)

- Open WeChat on your phone, tap the **+** → **Scan**, scan the QR code to complete the connection.

### 3. HarmonyOS Setup

Since the HarmonyOS WeChat version does not yet support the **ClawBot** feature, you can connect through **Zhuoyitong**:

#### Step 1: Install WeChat Dual Account

- Download **WeChat Dual Account** through **Zhuoyitong** and log in to WeChat again.

![wechat_harmony](../assets/images/wechat_harmony.png)

#### Step 2: Upgrade & Connect

- Follow the same upgrade and connection steps as in **Android / iOS Setup**.
# Connecting to Agentic Hub

JiuwenSwarm connects to the official Hub at `https://agentichub.openjiuwen.com` by default, with no extra configuration. Browsing, searching, and installing public assets do not require signing in. Publishing and deleting assets do. This page explains each setting and how to connect to a self-hosted Hub.

## Settings

| Setting | Purpose | Default |
|---|---|---|
| `AGENTIC_HUB_BASE_URL` | Hub root URL | `https://agentichub.openjiuwen.com` |
| `AGENTIC_HUB_USER_TOKEN` | User token for Hub endpoints that require an identity (publish, delete, recommend) | Empty |
| `AGENTIC_HUB_SYSTEM_TOKEN` | System token. Configure either this or the user token, not both | Empty |
| `AGENTIC_HUB_ALLOWED_DOWNLOAD_HOSTS` | Hosts allowed to serve asset packages, separated by commas | Huawei Cloud OBS wildcard domains, `127.0.0.1`, `localhost` |
| `AGENTIC_HUB_TIMEOUT` | Request timeout in seconds | `60` |
| `AGENTIC_HUB_ALLOW_INSECURE_HTTP` | Whether a Hub that uses plain HTTP is allowed | `false` |
| `AGENTIC_HUB_VERIFY_SSL` | Whether the Hub TLS certificate is verified when expert and expert-team packages are downloaded | Verified |

The legacy `TEAM_SKILLS_HUB_*` names are still accepted. A non-empty `AGENTIC_HUB_*` value wins. When it is empty, the legacy name is read.

## Ways to configure

All three ways write the same variables:

- **Environment variables or the `.env` file**: set the names from the table above.
- **Settings page**: fill in the Agentic Hub group on the configuration page. It contains the Hub URL, user token, system token, and download host allowlist.
- **TUI command**: run `/teamskills config --market-url <Hub URL> --token <token>`. The options `--system-token` and `--allowed-download-hosts` are also available.

Restart JiuwenSwarm after a change so that every process reads the new configuration.

The TUI commands `/teamskills publish` and `/teamskills delete` need a token from `--token` or `--system-token`. You can also set it in advance with `/teamskills config` or with the variables from the table. Pass `--market-url` to use a different Hub URL for a single command.

## Signing in to the Hub

In the publishing panel, click **Login with GitHub** or **Login with GitCode**. The browser opens the Hub sign-in page. After you authorize, you return to JiuwenSwarm and can submit the publication.

- The Hub handles sign-in. JiuwenSwarm does not store GitHub or GitCode application secrets.
- GitCode and GitHub are the supported sign-in methods. Other methods enabled on the Hub, such as Keycloak, cannot be started from inside JiuwenSwarm.
- The sign-in lasts for the current browser session only. After you close the page, publishing requires signing in again.

## Connecting to a self-hosted Hub

1. **Set the Hub URL**: set `AGENTIC_HUB_BASE_URL` to the Hub root URL, for example `https://hub.example.com`.
   - The URL must use `https` and must not include a path prefix. A Hub deployed under a subpath such as `https://example.com/hub` can be browsed, but signing in and publishing do not work.
   - Only the loopback address `http://127.0.0.1:<port>` can use HTTP directly. For any other HTTP URL, set `AGENTIC_HUB_ALLOW_INSECURE_HTTP=true` in a trusted test environment. Keep it `false` in production.
2. **Configure sign-in on the Hub**: follow the Hub guide [OAuth 登录配置](https://github.com/openJiuwen-ai/skillhub/blob/develop/docs/zh/6.%20%E8%BF%90%E7%BB%B4%E6%8C%87%E5%8D%97/%E5%9F%BA%E7%A1%80%E9%83%A8%E7%BD%B2/OAuth%E7%99%BB%E5%BD%95%E9%85%8D%E7%BD%AE.md) (Chinese) to enable GitCode or GitHub sign-in. Sign-in from JiuwenSwarm depends on it.
3. **Check the download allowlist**: JiuwenSwarm downloads asset packages from the download URL of each asset. When that host is not in the default allowlist, for example a self-hosted object storage service, add the hosts to `AGENTIC_HUB_ALLOWED_DOWNLOAD_HOSTS`, such as `hub.example.com,minio.example.com`. Setting this variable replaces the default list.
4. **Check network access**: the machine that runs JiuwenSwarm must be able to reach the Hub. Run `curl <Hub URL>/api/v1/site/config`. A JSON response means the Hub is reachable.

## Enterprise edition

`AGENTIC_HUB_AUTH_MODE` decides how the publisher identity is confirmed:

- `gitcode` (default): sign in to the Hub with GitCode or GitHub from inside JiuwenSwarm.
- `keycloak`: use the identity passed in by the gateway after sign-in. Users do not sign in to the Hub from inside JiuwenSwarm. The Hub URL must be a self-hosted Hub and cannot be the official Hub.

The Skill publishing store of the enterprise edition requires `keycloak`. Publishing is unavailable without it.

## Verification

1. After the restart, open **Skills → Marketplace → SwarmSkills Online Search** and search for a keyword. Results confirm that the Hub URL is reachable and allows anonymous access.
2. Open the **Publish** panel of a skill, confirm that the target Hub URL shown in the panel is correct, then sign in and submit.

Use the symptom to find what to check:

| Symptom | What to check |
|---|---|
| Search or install reports that the Hub cannot be reached | The Hub URL, and whether the machine that runs JiuwenSwarm can reach the Hub |
| Clicking sign in reports that sign-in could not start | Whether the Hub URL uses `https` without a path prefix, and whether an HTTP URL is used that is not allowed |
| Publishing still cannot be submitted after sign-in | Whether the Hub has GitCode or GitHub sign-in enabled |
| Install reports that the download host is not allowed | Whether the download host has been added to `AGENTIC_HUB_ALLOWED_DOWNLOAD_HOSTS` |

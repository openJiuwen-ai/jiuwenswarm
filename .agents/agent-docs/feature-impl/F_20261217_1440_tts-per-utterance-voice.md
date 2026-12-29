---
id: F_20261217_1440_tts-per-utterance-voice
title: TTS 按次音色选择、用户音色目录与语音设置
type: F
author: Hiennoob123
author_email: hienchuphan@gmail.com
modules:
  - agent-server
  - web-gateway
  - web-ui
files:
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/voice/VoiceCatalogSetting.tsx
  - jiuwenswarm/channels/web/frontend/src/features/settings/modules/voice/definition.ts
  - jiuwenswarm/channels/web/frontend/src/features/settings/services/settingsContract.ts
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/en.json
  - jiuwenswarm/channels/web/frontend/src/i18n/locales/zh.json
  - jiuwenswarm/common/config_panel/config_set_handlers.py
  - jiuwenswarm/common/speech.py
  - jiuwenswarm/common/voice_matching.py
  - jiuwenswarm/gateway/channel_manager/web/speech_handlers.py
  - jiuwenswarm/server/control/config_service.py
  - tests/unit_tests/common/test_common_regressions.py
  - tests/unit_tests/common/test_voice_matching.py
  - tests/unit_tests/gateway/test_app_web_handlers.py
  - tests/unit_tests/gateway/test_speech.py
designs: []
design_note: 按会议语音组件拆分先落地 TTS 部分；无独立 D 文档。MemberVoiceRegistry 为后续会议实现预留，本 PR 不接线会议路径。
migration_source: .agents/agent-docs/features/F_20261217_1440_tts-per-utterance-voice.md
migration_revision: 424563773872c2e9c4eda2c2c38b7ca7064bcda2
migration_blob: f9fd84c86198b8cf12b0777828167c739b2ea975
migration_sha256: f1631995f394a97d6dc9da878e9c26933820579d69309c42c3df6208686e7e66
---

# TTS 按次音色选择、用户音色目录与语音设置

## 范围

本 PR 对应会议语音能力中的 TTS 组件（#16168），与 ASR/麦克风输入组件（#16142）分开交付。范围包括：TTS 合成 RPC 的可选音色参数、用户维护的音色目录、成员音色匹配模型，以及 Voice 设置页中的 TTS 配置入口。会议路由、播放所有权、打断、成员发言锁和飞书接入不在本 PR 中。

当前只使用既有 OpenAI-compatible `POST /audio/speech` 链路，不引入新的 TTS provider 或客户端。请求体保持 `model`、`input`、`voice`、`response_format` 四个字段。

## 接口与配置

### `tts.synthesize`

在既有合成 RPC 上增加可选 `voice` 参数：

- `text`：必填，去空白后长度 1-800 字符。
- `voice`：可选字符串，去空白后最长 200 字符；`None` 或空白回落 `VOICE_TTS_VOICE` / `TTS_VOICE` 配置的默认音色。
- 参数类型或长度非法时返回 `BAD_REQUEST`，不调用合成服务；合成失败返回 `TTS_ERROR`。
- 成功时返回 `audio_base64`、`audio_mime` 和实际使用的 `model`；诊断日志记录 `voice`，但不记录转写正文。

### TTS 配置与密钥

- TTS 端点、模型、音色分别读取 `VOICE_TTS_ENDPOINT` / `TTS_API_BASE`、`VOICE_TTS_MODEL` / `TTS_MODEL_NAME`、`VOICE_TTS_VOICE` / `TTS_VOICE`，配置面板写入的是 `TTS_API_BASE`、`TTS_API_KEY`、`TTS_MODEL_NAME`、`TTS_VOICE`。
- `TTS_API_KEY` 在配置面板保存时加密，在 TTS 读取侧和配置读取侧按 `decrypt_api_key` 解密；`VOICE_API_KEY` 保持明文覆盖语义并优先于 `TTS_API_KEY`。这与既有 ASR 密钥处理对齐。
- 配置变更使用 `web_ui` reload scope，并与 ASR 配置项共用重载集合。

### Voice 设置页

Voice 设置页新增 “Speech synthesis” 区块，提供 TTS API Base、API Key（密码输入）、Model、Default Voice 四项，以及用户音色目录上传入口。目录入口展示当前解析路径、关闭配置时的状态、要求的 YAML 格式和上传反馈；上传通过 `tts.voice_catalog.upload` 发送，提交前在服务端校验。

## 用户音色目录

用户目录固定保存在 `get_config_dir()/voice_catalog.yaml`，在默认 Windows 环境下为 `%USERPROFILE%\.jiuwenswarm\config\voice_catalog.yaml`；设置 `JIUWENSWARM_DATA_DIR` 时随配置根目录变化。目录不存在时 `tts.voice_catalog.get` 返回未配置状态，`load_tts_voice_catalog` 明确报错。本 PR 不包含内置 `cosyvoice.yaml` 或其他内置音色目录，也没有内置回退目录。

格式示例如下：

```yaml
voices:
  - name: Anna
    voice_id: FunAudioLLM/CosyVoice2-0.5B:anna
    languages: [en, zh-CN]
    description: Steady female voice
    models: [FunAudioLLM/CosyVoice2-0.5B]
```

目录格式没有 `version` 字段。`voices` 顶层列表 1-200 项，每项必填 `name`、`voice_id`、`languages`，可选 `description`、`models`；未填 `models` 表示对所有 TTS 模型可用。目录总大小上限 256 KB，未知字段会被拒绝，`name` / `voice_id` 去空白后不能重复。`tts.voice_catalog.upload` 先校验再原子替换，校验失败时保留上一份目录。

## 成员音色匹配与会议接线状态

`MemberVoiceRegistry`、`VoiceAssignment` 以及目录的成员匹配逻辑属于**后续会议实现的准备步骤**。当前 PR 已把目录读取、校验和保存接入 `tts.voice_catalog.get` / `tts.voice_catalog.upload` 及 Voice 设置页；但 `MemberVoiceRegistry` 尚未被聊天 TTS 或会议路径消费，生产代码中没有调用方，只有单元测试覆盖。目标消费方是后续会议语音路由/播放实现，在该实现中再把稳定成员分配、语言和模型兼容性、显式偏好接入会议发言链路。本 PR 保留这些模型和匹配算法，是为了先固定契约和回归用例；它们不会在当前行为中静默生效。

## 验证

- `pytest tests/unit_tests/common/test_voice_matching.py tests/unit_tests/gateway/test_speech.py -q --no-cov`：56 passed。
- `pytest tests/unit_tests/common/test_common_regressions.py -q --no-cov -k tts_key_is_decrypted`：2 passed。
- `pytest tests/unit_tests/gateway/test_app_web_handlers.py -q --no-cov -k tts_config_mapping`：1 passed。
- 前端 `tsc --noEmit`：通过。
- 变更的 Python 文件执行 `ruff check`：通过。
- 未连接真实 TTS 供应商进行端到端验收；`VoiceCatalogSetting` 暂未增加组件级测试。

## 后续

- 会议实现消费 `MemberVoiceRegistry`，并完成成员音色到实际会议发言/播放链路的接线。
- ASR/麦克风采集、VAD 和流式转写由 #16142 独立交付。
- 会议路由、播放所有权与打断策略继续在后续 PR 处理。

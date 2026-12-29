# Multimodal model settings

In the personal edition, manage models under **Settings > Models > Multimodal models** and select them under **Settings > Agent > Tools**. Chat models, model groups, and decision models keep their existing settings.

## Realtime audio and video models

In **Settings > Models > Multimodal models**, choose **Add model**, select the **Realtime audio and video** purpose, and configure Qwen Omni or Doubao Seed-Realtime with its WebSocket endpoint, model identifier, API key, and voice. Realtime conversation and image understanding are selected by default. Realtime conversation cannot be removed; image understanding can be unchecked and is optional and controls whether images can be sent during realtime sessions. Realtime models appear alongside other multimodal models and support editing and deletion.

In **Settings > Voice**, turn on **Full-duplex realtime conversation** and select a saved realtime model. Turning it off hides model, reply language, and screen-sharing settings while retaining their saved values. **Add model** in the dropdown opens the model dialog directly. Saving selects the new model and also displays it in multimodal model management. Reply language and screen sharing remain separate settings. New connections use edited model settings; reconnect existing sessions to apply changes.

On first startup, saved realtime connections are imported into the catalogue while preserving the selected provider. After deleting the selected model, select a replacement before connecting.


## Image attachments in conversations

When the primary chat model supports images and native image input is enabled, uploaded images are sent directly with the current message. You do not need to repeat their paths in the message text. Images and documents such as PDFs can be uploaded together; documents continue to use their file-reading tools. Images remain available when you answer an interruption such as `ask_user` and continue the same task. Uploading new images with an answer replaces the previous images. Starting a new task without images does not reattach images from the previous task.

When native image input is disabled, unsupported, or unconfirmed, the existing image-understanding tools and capability notices still apply. Direct image reading depends on the current model and tool configuration.

Automatic image inheritance requires the original task context to remain available. If a service restart has discarded that image context, restoring an interruption record alone does not restore native image input. Upload the images again to continue reading them.

## Add and select models

Choose a purpose and one or more capabilities:

| Purpose | Capabilities |
| --- | --- |
| Multimodal understanding | Image processing, audio processing, video understanding |
| Multimodal generation | Image generation, video generation |

Select only capabilities the model actually supports. Existing provider and connection validation rules apply. For example, vLLM-Omni allows an empty API key and model name; other providers retain their existing requirements. The model display name fills when you leave the model-name field or select a model. Customized names are preserved; clearing the display name enables automatic filling again. Switching providers with an empty model name does not fill the provider name.

When adding a model or adding capabilities during an edit, saving lists the matching tools that are currently disabled in one confirmation. Choose **Enable and use this model** to bind those tools to the model and enable them, or **Keep off** to save the model while retaining their switches and existing selections. Unbound tools select the new model but remain disabled when you choose to keep them off. Already enabled tools retain their selections. Closing the confirmation or pressing Esc cancels the save.

Each tool dropdown lists matching models. Turning a tool off retains its selection; turning it back on uses that selection. Turning on an unconfigured tool opens the add dialog with its purpose and capability preselected. You can change both. If the saved model excludes the originating capability, it is still added and the originating tool stays unchanged.

When the add dialog is opened from a tool switch and you save only that tool's single capability, saving enables it without asking again. Changing the purpose or adding other capabilities requires confirmation for the actual tool list.

When adding or editing a model, the page checks for duplicate display names across the multimodal model list, including both understanding and generation models. Existing duplicate names are preserved, but must be changed before saving an edit.

Tool dropdowns and their options show only the display name. Hover over an option to see its actual model name, API address, and model ID.

## Edit and delete

Connection edits synchronize to every bound tool, including disabled tools. Removing a capability or changing purpose requires confirmation when an existing selection is affected. The confirmation lists those tools.

Deletion also requires confirmation and lists every bound tool, including disabled ones. After deletion or capability removal:

- Tools with another matching model select the first one in list order and retain their on/off state.
- Tools without a matching model have their selection and model configuration cleared and are turned off.

Cancelling confirmation does not save and retains the editing draft.

## Existing configuration and save results

The first Runtime startup after upgrading imports the five previous tool configurations. Opening settings only reads the migrated result. Models merge only when their purpose, full connection configuration, and advanced options are equal. Their capabilities are combined, while each tool retains its own switch. Incomplete historical values are preserved; editing and saving still requires the original form validation to pass.

Image, audio, and video configurations whose model names exactly equal their respective template placeholders (`your-vision-model-name`, `your-audio-model-name`, and `your-video-model-name`) are not imported, regardless of other connection values. These tools remain unbound and disabled. Adding a real matching model then selects it and enables the tool normally.

Historical environment-variable references resolve to their effective values using the existing rules. Equivalent address and image-model aliases are consolidated into the unified connection fields, so old aliases cannot override later edits. Separate historical audio transcription and question-answering model names are preserved until you change the unified model name, at which point both use the new name.

The server saves the catalogue, selections, and original execution fields together. **Saved, but could not be applied** means the files were saved; use **Retry** to apply them again. Existing hot-reload behavior applies, without a new configuration-snapshot guarantee for running tasks.

Saving follows the ordinary model settings flow: the server reads the current configuration and updates the model or tool targeted by the request. When multiple pages edit the same model, the last successful save wins. Every successful save triggers a reload, including saves with unchanged content. Deleting a model or removing capabilities still checks the currently affected tools and requires confirmation again if that list changes.

Web, AgentServer, the separate Gateway, and the protocol package require matching versions. The shared backend startup migration is upgraded for both editions. Enterprise settings do not gain model or tool entries, and the unmaintained TUI is outside this change. Gateway retains its existing edition routing without adding restrictions to the six new methods. Once the catalogue is initialized, old clients cannot directly overwrite the five managed model configurations.

## Matching dependencies and startup

The main repository's dependency declarations and lockfile reference available commits on the personal origin repositories: protocol `267c077fa832b25f7f64a913461c2124353bc911` and Gateway `21ffb3861c4907389ab300d8ca0106257e731132`. Both are on `feat/multimodal-model-settings`. Dependency synchronization installs these Git versions.

```bash
uv sync --locked
uv run --locked jiuwenswarm-app
```

Update the main source, pyproject.toml, and uv.lock together. For debug startup, use `uv run --locked jiuwenswarm-start debug --skip-build`. The dependency commits are in `xiaoyao42/agent-protocol` and `xiaoyao42/agent-gateway`; this change does not push or merge into upstream.

## Image memories and Portal

In personal chat, upload JPEG, PNG, or WebP using **+**, then explicitly ask to save the image to memory. The plugin waits for actual memory IDs. Uploading or asking about an image alone does not invoke the explicit save tool. Memory also requires local CLIP weights (image_clip_path or IMAGE_CLIP_PATH); other memory features remain available when image ingestion is unavailable.

Open **Memory → Memory repository → Image memories** to view or upload images. Cards contain the original-image preview, tags, and full memory text. Large previews are compressed and stored in the same KV revision while original evidence is retained. If a result is unknown, refresh and reconcile the list before retrying.

Portal keeps separate image, video, audio, and embedding settings, inheriting the matching Swarm model purposes. Reread Portal settings after a host configuration change. Portal does not write settings back to Swarm. Image model changes require a restart and do not reprocess historical memories. Blurred small text may be misrecognized by OCR.


## Audio memories

Attach WAV, MP3 or M4A using the chat plus button and explicitly ask to remember it. Enable the memory plugin and configure audio understanding and a text model. The tool waits for actual memory IDs. Portal accepts audio uploads up to 32 MiB. Compact cards offer playback, a brief summary and collapsed tags; details include seeking, full content and tag editing. Portal uploads retain the original for playback after restart. Historical memories without an original still retain text and transcript evidence.

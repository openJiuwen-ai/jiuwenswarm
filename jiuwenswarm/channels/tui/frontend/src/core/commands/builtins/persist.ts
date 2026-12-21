import { sessionCreationOptions } from "./session-options.js";
import { generateCreateToken } from "../../session-state.js";
import { addError, addInfo } from "../helpers.js";
import { CommandKind, type SlashCommand } from "../types.js";

export function createPersistCommand(): SlashCommand {
  return {
    name: "persist",
    description: "Start a Persist Session and send its first task",
    usage: "/persist [--work | --code [directory] --] <task>",
    example: "/persist continue building the login flow",
    argGuide: "<task>",
    takesArgs: true,
    kind: CommandKind.BUILT_IN,
    action: async (ctx, args) => {
      if (ctx.isProcessing) {
        ctx.addItem(addError(ctx.sessionId, "session is busy"));
        return;
      }

      let selection;
      try {
        selection = sessionCreationOptions(ctx, args, true);
      } catch (error) {
        ctx.addItem(addError(ctx.sessionId, String(error)));
        return;
      }
      const { task: content, ...options } = selection;
      const created = await ctx.request<{ session_id?: string; sessionId?: string }>(
        "session.create",
        {
          create_token: generateCreateToken(),
          previous_session_id: ctx.sessionId,
          previous_mode: ctx.mode,
          ...options,
        },
      );
      const nextId = created.session_id ?? created.sessionId;
      if (!nextId) throw new Error("session.create did not return a session id");

      ctx.setMode?.(options.mode);
      ctx.setCurrentProjectDir?.(options.project_dir ?? "");
      ctx.updateSession(nextId);
      ctx.clearEntries();
      ctx.addItem(addInfo(nextId, `Started Persist Session ${nextId}`, "i"));
      try {
        await ctx.restoreHistory(nextId);
      } catch (error) {
        const detail = error instanceof Error ? error.message : String(error);
        ctx.addItem(addError(nextId, ctx.preferredLanguage === "zh"
          ? `持久会话已创建，但首条任务未发送：${detail}`
          : `Persist Session was created, but its first task was not sent: ${detail}`));
        return;
      }
      if (!ctx.sendMessage(content, undefined, options.mode)) {
        ctx.addItem(addError(nextId, "failed to send the first Persist Session task"));
      }
    },
  };
}

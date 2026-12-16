import { sessionCreationOptions } from "./session-options.js";
import { generateCreateToken } from "../../session-state.js";
import { addCommandEcho, addError, addInfo } from "../helpers.js";
import { CommandKind, type SlashCommand } from "../types.js";

export function createClearCommand(): SlashCommand {
  return {
    name: "clear",
    altNames: ["reset"],
    description: "Clear conversation history and free up context",
    usage: "/clear [--work | --code [directory]] [--persist|--persist-session]",
    example: "/new",
    argGuide: "[--work | --code [directory]] [--persist|--persist-session]",
    takesArgs: true,
    kind: CommandKind.BUILT_IN,
    action: async (ctx, args) => {
      if (ctx.isProcessing) {
        ctx.addItem(
          addError(ctx.sessionId, "session is busy; stop the current run before clearing"),
        );
        return;
      }
      let options;
      try {
        const { task: _task, ...parsed } = sessionCreationOptions(ctx, args);
        options = parsed;
      } catch (error) {
        ctx.addItem(addError(ctx.sessionId, String(error)));
        return;
      }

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

      ctx.setMode(options.mode);
      ctx.setCurrentProjectDir(options.project_dir ?? "");
      ctx.updateSession(nextId);
      ctx.setSessionTitle("");
      ctx.clearEntries();
      ctx.addItem(addCommandEcho(nextId, "/clear"));
      ctx.addItem(addInfo(nextId, `Started a fresh conversation in ${nextId}`, "i"));
      await ctx.restoreHistory(nextId);
    },
  };
}

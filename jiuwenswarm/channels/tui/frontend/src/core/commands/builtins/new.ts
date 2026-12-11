import { sessionCreationOptions } from "./session-options.js";
import { generateCreateToken } from "../../session-state.js";
import { makeItem } from "../helpers.js";
import { CommandKind, type SlashCommand } from "../types.js";

export function createNewCommand(): SlashCommand {
  return {
    name: "new",
    description: "Create and switch to a session",
    usage: "/new [--work | --code [directory]] [--persist|--persist-session]",
    example: "/new",
    argGuide: "[--work | --code [directory]] [--persist|--persist-session]",
    takesArgs: true,
    kind: CommandKind.BUILT_IN,
    action: async (ctx, args) => {
      if (ctx.isProcessing) {
        ctx.addItem(makeItem(ctx.sessionId, "error", "session is busy"));
        return;
      }
      let options;
      try {
        const { task: _task, ...parsed } = sessionCreationOptions(ctx, args);
        options = parsed;
      } catch (error) {
        ctx.addItem(makeItem(ctx.sessionId, "error", String(error)));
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
      ctx.clearEntries();
      ctx.addItem(makeItem(nextId, "info", `Switched to session ${nextId}`, "i"));
      await ctx.restoreHistory(nextId);
    },
  };
}

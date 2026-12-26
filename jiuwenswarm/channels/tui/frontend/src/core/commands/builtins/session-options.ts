import { resolve } from "node:path";
import { homedir } from "node:os";
import { normalizeToClientMode, type ClientMode } from "../../modes.js";
import type { CommandContext } from "../types.js";

export function sessionEnvironment(mode: string): "work" | "code" {
  return (normalizeToClientMode(mode) ?? "agent.work.normal").includes(".code.") ? "code" : "work";
}

export function modeWithEnvironment(mode: string, environment: string): ClientMode {
  const current = (normalizeToClientMode(mode) ?? "agent.work.normal").split(".");
  return `${current[0]}.${environment}.${current[2]}` as ClientMode;
}

/** Parse creation options without changing the current session or directory. */
export function sessionCreationOptions(ctx: CommandContext, raw: string, withTask = false) {
  let options = raw.trim();
  let task = "";
  if (withTask) {
    const separator = /(?:^|\s)--(?:\s|$)/.exec(options);
    if (separator) {
      task = options.slice(separator.index + separator[0].length).trim();
      options = options.slice(0, separator.index).trim();
    } else {
      const prefix = /^(?:(?:--work|--code)(?:\s+|$))+/.exec(options)?.[0] ?? "";
      task = options.slice(prefix.length).trim();
      options = prefix.trim();
    }
  }
  const tokens = options.match(/"[^"\n]*"|'[^'\n]*'|[^\s]+/g) ?? [];
  if (tokens.some((token) => /^["']/.test(token) && token.at(-1) !== token[0])) {
    throw new Error("Close the quoted directory path.");
  }
  const parts = tokens.map((token) => /^["']/.test(token) ? token.slice(1, -1) : token);
  if (parts.includes("--work") && parts.includes("--code")) {
    throw new Error("Choose either --work or --code.");
  }
  const environment = parts.includes("--work") ? "work" : parts.includes("--code") ? "code" : sessionEnvironment(ctx.mode);
  const paths = parts.filter((part) => !["--work", "--code", "--persist", "--persist-session"].includes(part));
  if (paths.some((part) => part.startsWith("--")) || paths.length > 1 || (paths.length && !parts.includes("--code"))) {
    throw new Error("Usage: [--work | --code [directory]] [--persist]");
  }
  if (withTask && !task) throw new Error("Usage: /persist [--work | --code [directory] --] <task>");
  let project = parts.includes("--work") ? "" : (ctx.getSessionProjectDir?.() ?? ctx.getCurrentProjectDir?.() ?? "");
  if (environment === "code") {
    const rawPath = paths[0] || ctx.getCurrentProjectDir?.() || process.cwd();
    project = resolve(rawPath === "~" ? homedir() : rawPath.startsWith("~/") ? homedir() + rawPath.slice(1) : rawPath);
    if (ctx.validateDirPath && ctx.validateDirPath(project) !== "valid") {
      throw new Error("The code directory must exist and be accessible.");
    }
  }
  return {
    mode: modeWithEnvironment(ctx.mode, environment),
    work_mode: environment,
    project_dir: project,
    cwd: project,
    _work_mode_explicit: true,
    ...(withTask || parts.includes("--persist") || parts.includes("--persist-session") ? { persist_session: true } : {}),
    task,
  };
}

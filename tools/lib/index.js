import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  apply as mcpApply,
  Config as mcpConfig,
  inject as mcpInject,
  name as mcpName,
} from "@deepseek-ai/dsh-mcp-client";

export const name = "quiz-tools";
export const inject = ["tools"];

const McpClient = {
  name: mcpName,
  inject: mcpInject,
  Config: mcpConfig,
  apply: mcpApply,
};

export async function apply(ctx) {
  // This module lives in <pkg>/lib and the server in <pkg>/server, so DSH starts the
  // same server, with the same command, that .mcp.json starts for Claude Code.
  const serverDir = join(dirname(fileURLToPath(import.meta.url)), "..", "server");

  // Awaited, so DSH starts no turn before the server's tools are listed: a one-shot run has only one.
  await ctx.plugin(McpClient, {
    transport: "stdio",
    serverName: "quiz",
    command: "uv",
    args: ["run", "--quiet", "--frozen", "--no-dev", "--project", serverDir, "quiz-tools-mcp"],
  });
}

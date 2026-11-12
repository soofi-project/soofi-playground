// soofi-pi-guard — soofi-guard's parts 1 and 2 (opencode/plugins/soofi-guard.js)
// for Pi (@earendil-works/pi-coding-agent 1.5.0), 2026-11-10.
//
// Pi's system prompt never says how a task ends, so Soofi-S often signals
// completion by RUNNING `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`, Pi
// executes it, and the model echoes again until the agent times out. And
// Pi's bash starts every call afresh in the session cwd, so `cd werkzeug`
// followed by `git ls-files` fails ("not a git repository"). soofi-guard answered both
// for opencode; the rules and the refusal text below are its own:
//
// 1. Shell state. The target of a leading `cd` is remembered and later bash
//    calls start there (Pi's bash has no workdir parameter: the built-in tool
//    is re-registered with a spawnHook that sets the cwd; its name,
//    description and schema stay Pi's). Relative `path`s of read/edit/write
//    are resolved against the same directory.
// 2. Completion by command. A bare literal echo/printf (COMMUNICATION and not
//    SHELL_SYNTAX, the test classify.py and soofi-guard.js share) and any call
//    repeated identically REPEAT_NUDGE times in a row is not executed: the
//    model gets soofi-guard's error. After MAX_STRIKES refusals the run ends
//    (Pi's `terminate`).
//
// Part 3 of soofi-guard (actions written as text) is left to the vLLM parser.
// SOOFI_GUARD=0 turns everything off.
import fs from "node:fs"
import path from "node:path"
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent"
import { createBashTool, isToolCallEventType } from "@earendil-works/pi-coding-agent"

const REPEAT_NUDGE = 3 // identical consecutive calls before the call is refused
const MAX_STRIKES = 2 // refused completion signals before the run is ended

const COMMUNICATION = /^(echo|printf)(\s|$)/
const SHELL_SYNTAX = /[$`><|;&\n\\]|\b(eval|exec)\b/
const LEADING_CD = /^\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(&&|;|\n|$)/
const PATH_TOOLS = ["read", "edit", "write"]

export default function (pi: ExtensionAPI) {
  if (process.env.SOOFI_GUARD === "0") return

  const base = process.cwd()
  let cwd: string | null = null // remembered directory, null = Pi's own
  let last: string | null = null
  let repeats = 0
  let strikes = 0
  const callCwd = new Map<string, string>() // toolCallId -> directory to run in

  const refuse = (why: string) => {
    strikes++
    if (strikes >= MAX_STRIKES)
      return { block: true, reason: "Session stopped: the task was already reported as complete.", terminate: true }
    return {
      block: true,
      reason:
        `Not executed: ${why}. Nothing is shown to the user this way, and a tool ` +
        "call always means you are still working. If the task is done, reply " +
        "now with your final answer as plain text and make no tool call.",
    }
  }

  const bash = createBashTool(base)
  pi.registerTool({
    ...bash,
    execute: async (id: string, params: any, signal: any, onUpdate: any, ctx: any) => {
      const dir = callCwd.get(id)
      callCwd.delete(id)
      if (!dir) return bash.execute(id, params, signal, onUpdate, ctx)
      const tool = createBashTool(base, { spawnHook: (c: any) => ({ ...c, cwd: dir }) })
      return tool.execute(id, params, signal, onUpdate, ctx)
    },
  })

  pi.on("tool_call", async (event: any) => {
    const args = event.input ?? {}

    // 2b. identical consecutive calls
    const key = event.toolName + " " + JSON.stringify(args)
    repeats = key === last ? repeats + 1 : 1
    last = key
    if (repeats >= REPEAT_NUDGE) return refuse(`the same ${event.toolName} call ${repeats} times in a row`)

    if (isToolCallEventType("bash", event) && typeof args.command === "string") {
      const cmd = args.command.trim()

      // 2a. bare echo/printf used to talk or to announce completion
      if (COMMUNICATION.test(cmd) && !SHELL_SYNTAX.test(cmd)) return refuse("echo/printf used to report status")

      // 1. persistent working directory
      if (cwd) callCwd.set(event.toolCallId, cwd)
      const m = LEADING_CD.exec(args.command)
      if (m) {
        const target = m[1].replace(/^["']|["']$/g, "")
        if (!target.includes("$") && !target.startsWith("~") && target !== "-") {
          const next = path.resolve(cwd ?? base, target)
          try {
            if (fs.statSync(next).isDirectory()) cwd = next
          } catch {}
        }
      }
      return
    }

    // 1. relative paths of the file tools, against the same directory
    if (cwd && PATH_TOOLS.includes(event.toolName) && typeof args.path === "string" && !path.isAbsolute(args.path)
        && !args.path.startsWith("~"))
      args.path = path.resolve(cwd, args.path)
  })
}

// soofi-guard — harness-side workarounds for Soofi-S in opencode.
//
// Loaded from opencode.jsonc ("plugin"), mounted to /config/plugins. Every
// part answers a failure seen when measuring Soofi-S under opencode. They are
// workarounds for model behaviour, not features: re-measure without this
// plugin (SOOFI_GUARD=0) on every new checkpoint.
//
// 1. Shell state. opencode's bash tool description promises "a persistent
//    shell session", but every call is a fresh shell, so `cd projekt` followed
//    by `cat README.md` fails. Soofi-S never uses the `workdir` parameter the
//    description offers instead. This part makes the promise true for the one
//    piece of state that matters: it remembers the target of a leading `cd`
//    per session and fills in `workdir` on later calls that do not set one.
//
// 2. Completion by command. Soofi-S signals "done" by RUNNING a command
//    (`echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`, `echo 'done'`), while
//    opencode ends a session only on a message with no tool call — so the
//    echo is executed, fed back, and the model echoes again, for hundreds of
//    turns.
//    opencode's own doom_loop guard compares tool calls within ONE message
//    and never fires. Here, a bare literal echo/printf (no variables,
//    redirection, pipes or command chaining — i.e. pure communication, which
//    the tool description itself forbids) is not executed: the model gets an
//    error telling it to answer in plain text. The same happens for any tool
//    call repeated identically REPEAT_NUDGE times in a row. If it carries on
//    regardless, the session is aborted; the final summary the model wrote
//    alongside its echoes is kept. False positive by design: a task that
//    genuinely asks for a bare `echo hello` is refused too.
//
// 3. Actions written as text. Soofi-S sometimes answers with a Terminus-2
//    action — {"analysis", "plan", "commands": [{"keystrokes"}],
//    "task_complete": false}, or just its bare command objects
//    ({"command": "cat > f << 'EOF' …", "duration": 0.1}) — or a tool call
//    spelled out as JSON ({"tool": "write", "command": {...}}), as plain text
//    instead of calling a tool; opencode reads that as the final answer and
//    nothing is executed.
//    Such a turn is RETRIED, not argued with: a follow-up prompt keeps the
//    run alive, and `experimental.chat.messages.transform` removes both the
//    offending assistant message and that follow-up from what the model sees
//    next, so the next request is the original context again and the model
//    simply samples anew (temperature 0.55). An earlier version instead sent
//    a "Stop, nothing ran" message and left the JSON in the context; the
//    model copied its own block back and argued in its reasoning that the
//    instructions required JSON.
//    A block that says "task_complete": true is different: it is the model's
//    way of ending, and if tools actually ran in this turn it is taken as
//    the final answer, rewritten to its "analysis" prose.
//
//    The same retry applies to a step that ends ("stop") with neither text
//    nor a tool call: the whole answer stayed inside the reasoning — seen as
//    a Terminus block in the reasoning, closed by a LITERAL "<|im_end|>" and
//    no </think> — and opencode would end the session on an empty message.
//
// 3c. Work reported, nothing run (added 2026-10-19). The first turn
//    makes no tool call at all and ends with a report in the past tense —
//    "Created quad2.py with …", "We then ran the file … and obtained 55",
//    "The file fib.py was created … was then executed" —
//    often after the commands themselves as bare text (`cat > f << 'EOF'`).
//    Formally a perfect final answer, so 3 cannot see it. It is retried the
//    same way when the step ends ("stop") while NO tool has run in this
//    session yet and the text claims an action or spells out shell commands.
//    Session, not turn: "what did you do?" after real work is answered
//    without a tool call and legitimately in the past tense. A plain chat
//    answer in a fresh session that happens to match is resampled up to
//    MAX_RETRIES times and then stands.
//
// 4. Tool-call residue in answers. The model's usual final turn is
//    "summary, then a completion call"; when it writes the summary as plain
//    text it often still closes it like a parameter value —
//    `</parameter></function></tool_call>` with no opening tags, at the end
//    or between two paragraphs. Lines that are nothing but such a closing
//    tag are dropped from text parts, outside code fences.
//
// Env: SOOFI_GUARD=0 disables everything (for A/B runs; `docker exec -e`).
// SOOFI_GUARD_DEBUG=1 mirrors its log lines (service "soofi-guard") to stderr.

import fs from "node:fs"
import path from "node:path"

const REPEAT_NUDGE = 3 // identical consecutive calls before the call is refused
const MAX_STRIKES = 2 // refused completion signals before the session is aborted
const MAX_RETRIES = 3 // resamples of a text-only action per user turn

const COMMUNICATION = /^(echo|printf)(\s|$)/
const SHELL_SYNTAX = /[$`><|;&\n\\]|\b(eval|exec)\b/
const LEADING_CD = /^\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(&&|;|\n|$)/
const TERMINUS = /"commands"\s*:\s*\[/
const TERMINUS_ACT = /"keystrokes"\s*:|"task_complete"\s*:/
const JSON_CALL = /^\s*(```(json)?\s*)?\{[\s\S]*"(tool|tool_name|tool_calls|name|function)"\s*:[\s\S]*"(arguments|command|parameters|input)"\s*:/
const DONE = /"task_complete"\s*:\s*true/
// A text part that opens with a JSON object keyed like an action.
// tool_name / tool_calls (both regexes) and path / filePath / file_path /
// edits (a tool's arguments without its name, OpenClaw's edit) added
// 2026-11-08: forms seen in captured replies that passed as plain text.
const ACTION_START = /^\s*(```(json)?\s*)?\{\s*"(analysis|plan|commands?|keystrokes|tool|tool_name|tool_calls|name|function|path|filePath|file_path|edits)"\s*:/
const textAction = (t) => ACTION_START.test(t) || JSON_CALL.test(t) || (TERMINUS.test(t) && TERMINUS_ACT.test(t))
// 3c: a report of work done, or shell commands written out as text.
const CLAIM =
  /\b(I|we)\s+(have\s+)?(then\s+)?(created|wrote|ran|executed|displayed|showed|committed|fixed|edited|updated|saved)\b|^\s*(report:\s*)?(created|wrote|executed|ran|displayed|committed|fixed|edited|updated|saved)\b|\b(was|were|has been|have been)\s+(then\s+)?(created|written|executed|run|displayed|shown|committed|fixed|edited|updated|saved)\b|\b(habe|haben)\b[^.\n]{0,80}\b(erstellt|angelegt|geschrieben|ausgeführt|committet|behoben|gespeichert|angezeigt)\b/im
const SHELL_TEXT = /<<\s*['"]?EOF|^\s*(cat\s*>|python3?\s+\S+\.py\b|git\s+commit\b|bash\s+\S+\.sh\b)/m
const RESIDUE = /(\s*<\/(parameter|function|tool_call)>)+\s*(<\/?)?\s*$/
const RESIDUE_LINE = /^\s*<\/(parameter|function|tool_call)>\s*$/
const stripResidue = (t) => {
  let fence = false
  const kept = t.split("\n").filter((line) => {
    if (/^\s*```/.test(line)) fence = !fence
    return fence || !RESIDUE_LINE.test(line)
  })
  return kept.join("\n").replace(RESIDUE, "")
}

// Shown in the transcript only; the model never sees it (see part 3).
const RETRY_TEXT =
  "[soofi-guard] The previous reply was an action written as text, or a " +
  "report of work no tool had done; nothing was executed. It was discarded " +
  "and the turn is being retried."

export const SoofiGuard = async ({ client, directory }) => {
  if (process.env.SOOFI_GUARD === "0") return {}

  const state = new Map() // sessionID -> per-session state
  const discard = new Set() // assistant message IDs hidden from the model
  const content = new Map() // assistant message ID -> it has text or a tool call
  const claimed = new Set() // assistant message IDs that report work (3c)
  const get = (id) => {
    if (!state.has(id))
      state.set(id, { cwd: null, last: null, repeats: 0, strikes: 0, executed: 0, ever: 0, retries: 0 })
    return state.get(id)
  }
  const log = async (level, message, extra = {}) => {
    if (process.env.SOOFI_GUARD_DEBUG === "1")
      console.error(`[soofi-guard] ${level} ${message} ${JSON.stringify(extra)}`)
    try {
      await client.app?.log?.({ body: { service: "soofi-guard", level, message, extra } })
    } catch {}
  }

  // The plugin client's SDK generation is not part of any contract; accept
  // both call shapes (v2: flat params, v1: {path, body}).
  const call = async (fn, v2, v1) => {
    try {
      const r = await fn(v2)
      if (!r?.error) return r
    } catch {}
    return fn(v1)
  }
  const abort = (id) =>
    call(client.session.abort.bind(client.session), { sessionID: id }, { path: { id } })
  const prompt = (id, text) =>
    call(
      (client.session.promptAsync ?? client.session.prompt).bind(client.session),
      { sessionID: id, parts: [{ type: "text", text }] },
      { path: { id }, body: { parts: [{ type: "text", text }] } },
    )

  const refuse = async (s, sessionID, why) => {
    s.strikes++
    await log("warn", `refused (${s.strikes}/${MAX_STRIKES}): ${why}`, { sessionID })
    if (s.strikes >= MAX_STRIKES) {
      await log("warn", "aborting session: completion signalled by tool call again", { sessionID })
      setTimeout(() => abort(sessionID).catch(() => {}), 0)
      throw new Error("Session stopped: the task was already reported as complete.")
    }
    throw new Error(
      `Not executed: ${why}. Nothing is shown to the user this way, and a tool ` +
        "call always means you are still working. If the task is done, reply " +
        "now with your final answer as plain text and make no tool call.",
    )
  }

  // The prose inside a Terminus block, for use as the final answer.
  const prose = (t) => {
    const i = t.indexOf("{")
    const j = t.lastIndexOf("}")
    try {
      const o = JSON.parse(t.slice(i, j + 1))
      const parts = [o.analysis, o.plan].filter((x) => typeof x === "string" && x.trim())
      if (parts.length) return parts.join("\n\n")
    } catch {}
    const m = /"analysis"\s*:\s*"((?:[^"\\]|\\.)*)"/.exec(t)
    if (m) {
      try {
        return JSON.parse(`"${m[1]}"`)
      } catch {}
    }
    return null
  }

  // Hide an assistant message from the model and resample the turn.
  const retry = async (sessionID, messageID, why) => {
    const s = get(sessionID)
    if (s.retries >= MAX_RETRIES) {
      await log("warn", `${why} again, retries exhausted`, { sessionID })
      return
    }
    s.retries++
    discard.add(messageID)
    await log("warn", `${why}, retrying (${s.retries}/${MAX_RETRIES})`, { sessionID })
    prompt(sessionID, RETRY_TEXT).catch(() => {})
  }

  return {
    // A real user message starts a new turn; the retry prompt does not.
    "chat.message": async (input, output) => {
      const text = (output.parts ?? []).map((p) => p.text ?? "").join("")
      if (text === RETRY_TEXT) return
      const s = get(input.sessionID)
      s.executed = 0
      s.retries = 0
    },

    "tool.execute.before": async (input, output) => {
      const s = get(input.sessionID)
      const args = output.args ?? {}

      // 2b. identical consecutive calls, across messages
      const key = input.tool + " " + JSON.stringify(args)
      s.repeats = key === s.last ? s.repeats + 1 : 1
      s.last = key
      if (s.repeats >= REPEAT_NUDGE)
        await refuse(s, input.sessionID, `the same ${input.tool} call ${s.repeats} times in a row`)

      if (input.tool === "bash" && typeof args.command === "string") {
        const cmd = args.command.trim()

        // 2a. bare echo/printf used to talk or to announce completion
        if (COMMUNICATION.test(cmd) && !SHELL_SYNTAX.test(cmd))
          await refuse(s, input.sessionID, "echo/printf used to report status")

        // 1. persistent working directory
        if (!args.workdir && s.cwd) {
          args.workdir = s.cwd
          await log("debug", `workdir <- ${s.cwd}`, { sessionID: input.sessionID })
        }
        const m = LEADING_CD.exec(args.command)
        if (m) {
          const target = m[1].replace(/^["']|["']$/g, "")
          if (!target.includes("$") && !target.startsWith("~") && target !== "-") {
            const next = path.resolve(args.workdir ?? directory, target)
            try {
              if (fs.statSync(next).isDirectory()) s.cwd = next
            } catch {}
          }
        }
      }
      s.executed++
      s.ever++
    },

    // 3. Runs as each text part finishes, while the turn is still in flight —
    // `opencode run` exits on session.idle, and a prompt sent later loses
    // that race (measured). The returned text replaces the part's text.
    "experimental.text.complete": async (input, output) => {
      // 4. tool-call closing tags left in the prose
      if (/<\/(parameter|function|tool_call)>/.test(output.text ?? "")) output.text = stripResidue(output.text)
      const t = output.text ?? ""
      if (!textAction(t)) {
        if (t.trim()) content.set(input.messageID, true)
        // 3c: only marked here; whether the step also calls a tool is known
        // at step-finish (event below).
        if (get(input.sessionID).ever === 0 && (CLAIM.test(t) || SHELL_TEXT.test(t)))
          claimed.add(input.messageID)
        return
      }
      const terminus = TERMINUS.test(t) && TERMINUS_ACT.test(t)
      const s = get(input.sessionID)

      if (terminus && DONE.test(t) && s.executed > 0) {
        const p = prose(t)
        await log("debug", "Terminus completion after real work, taken as the answer", {
          sessionID: input.sessionID,
        })
        if (p) output.text = p
        content.set(input.messageID, true)
        return
      }
      await retry(input.sessionID, input.messageID, "action written as text")
    },

    // 3b. A step that stopped with nothing to show — and 3c, one that reported
    // work although no tool has run. Fires on the step-finish
    // part, before the session goes idle, like text.complete above.
    event: async ({ event }) => {
      if (event?.type !== "message.part.updated") return
      const part = event.properties?.part
      if (!part?.messageID) return
      if (part.type === "tool") content.set(part.messageID, true)
      if (part.type !== "step-finish" || part.reason !== "stop") return
      if (discard.has(part.messageID)) return
      if (claimed.has(part.messageID) && get(part.sessionID).ever === 0)
        return retry(part.sessionID, part.messageID, "work reported before any tool ran")
      if (content.get(part.messageID)) return
      await retry(part.sessionID, part.messageID, "step ended with neither text nor a tool call")
    },

    // What the model sees: drop retried turns and the prompts that retried them.
    "experimental.chat.messages.transform": async (_input, output) => {
      const msgs = output.messages
      if (!Array.isArray(msgs) || discard.size === 0) return
      for (let i = msgs.length - 1; i >= 0; i--) {
        const m = msgs[i]
        const text = (m.parts ?? []).map((p) => (p.type === "text" ? p.text ?? "" : "")).join("")
        if (discard.has(m.info?.id) || (m.info?.role === "user" && text === RETRY_TEXT))
          msgs.splice(i, 1)
      }
    },
  }
}

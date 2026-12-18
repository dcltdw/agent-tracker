// Agent tracker plugin for OpenCode: six agent_state_* tools and a /done command.
// It writes the agent-written files of oc-<session id> in the tracker's state directory; it never talks to the tracker.
import fs from "node:fs"
import os from "node:os"
import path from "node:path"
import { fileURLToPath } from "node:url"

const TEXT_LIMIT = 500
const TITLE_LIMIT = 80
const RECORD_LIMIT = 6000
const NOTE_LIMIT = 300
const WORD_LIMITS = { normal: 120, major: 450 }
const OUTCOMES = ["shipped", "partial", "abandoned", "finding", "in-progress"]
const MISSING_FRONTMATTER = "missing frontmatter: start with a '---' line, end it with another"
const TICKET = /^[A-Z][A-Z0-9]+-[0-9]+$/
const URL_START = /\b(?:https?:\/\/|www\.)/i
const FRONTMATTER = /^---\n([\s\S]*?)\n---/
const SESSION_ID = /^[A-Za-z0-9_-]+$/

// Names, descriptions and input schemas, in registration order.
const TOOLS = [
  {
    "name": "agent_state_title",
    "description": "Agent tracker: set this session's title, a short name for the real task (at most 80 characters, e.g. 'Checkout rate-limit question (PROJ-123)'). Shown on the dashboard and in the work log in place of the prompt-derived title. Set it once the task is understood. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "Plain text, at most 500 characters."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_summary",
    "description": "Agent tracker: record a 1-2 sentence present-tense summary of what this session is doing and for which ticket or repo. Overwrites the previous summary. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "Plain text, at most 500 characters."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_log",
    "description": "Agent tracker: add one work-log line for something just accomplished (past tense, one or two sentences, at most 40 words; say why it mattered when that isn't obvious). Not progress chatter or housekeeping (status page updated, branch deleted, rebased). Never secrets or tokens. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "Plain text, at most 500 characters."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_record",
    "description": "Agent tracker: save this session's review record (overwrites the last one). Markdown, at most 6000 characters: a frontmatter block (weight: major|normal, outcome: shipped|partial|abandoned|finding|in-progress, optional tickets/repos/prs as [a, b] lists), then paragraphs whose first sentence is the headline. Write it at milestones and before done; housekeeping-only sessions write none. See the agent-state skill. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "text": {
          "type": "string",
          "description": "The whole record, frontmatter included."
        }
      },
      "required": [
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_release_note",
    "description": "Agent tracker: when a PR you worked on merges, save one plain-words sentence on what its ticket's merged work changes, for a manager (under about 25 words; no PR numbers, links or jargon). It shows on the dashboard's 'not yet in prod' card. The latest note for a ticket wins, so cover everything merged on it so far. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {
        "ticket": {
          "type": "string",
          "description": "The Jira key, e.g. PROJ-123."
        },
        "text": {
          "type": "string",
          "description": "One sentence, at most 300 characters, no links."
        }
      },
      "required": [
        "ticket",
        "text"
      ],
      "additionalProperties": false
    }
  },
  {
    "name": "agent_state_done",
    "description": "Agent tracker: mark this session finished. Call it only when the user confirms the task is finished, or says /done. Top-level sessions only.",
    "input": {
      "type": "object",
      "properties": {},
      "additionalProperties": false
    }
  }
]

// --- where the files go -----------------------------------------------------------------------------------------

function home() {
  return process.env.HOME || os.homedir()
}

function appRoot() {
  const here = path.dirname(fs.realpathSync(fileURLToPath(import.meta.url)))
  return path.dirname(here)
}

function stateDir() {
  const fromEnv = process.env.AGENT_TRACKER_STATE_DIR
  if (fromEnv) return fromEnv
  try {
    const local = JSON.parse(fs.readFileSync(path.join(appRoot(), "local.json"), "utf8"))
    const value = local && local.state_dir
    if (typeof value === "string" && value.trim() !== "") {
      const trimmed = value.trim()
      if (trimmed === "~") return home()
      if (trimmed.startsWith("~/")) return home() + trimmed.slice(1)
      return trimmed
    }
  } catch (e) {
    // no usable local.json: fall through to the default
  }
  return path.join(home(), ".agent-tracker", "states")
}

// --- writing ----------------------------------------------------------------------------------------------------

function makeFolder(folder) {
  fs.mkdirSync(folder, { recursive: true, mode: 0o777 })
}

function writeAtomic(file, text) {
  const tmp = `${file}.tmp-${process.pid}-${Date.now()}`
  try {
    fs.writeFileSync(tmp, text, { mode: 0o644 })
    fs.renameSync(tmp, file)
  } catch (e) {
    try { fs.unlinkSync(tmp) } catch (e2) { /* nothing to clean */ }
    throw e
  }
}

function stamp() {
  const now = Date.now()
  return { ts: new Date(now).toISOString(), epoch: now / 1000 }
}

// --- checking ---------------------------------------------------------------------------------------------------

function asText(value) {
  return value === undefined || value === null ? "" : String(value)
}

function cleanText(value) {
  return asText(value).trim().slice(0, TEXT_LIMIT)
}

function unquote(text) {
  return text.replace(/^['"]+/, "").replace(/['"]+$/, "")
}

function parseFrontmatter(block) {
  const fields = new Map()
  for (const line of block.split("\n")) {
    const at = line.indexOf(":")
    if (at < 0) continue
    const name = line.slice(0, at).trim()
    const value = line.slice(at + 1).trim()
    if (value.startsWith("[") && value.endsWith("]") && value.length >= 2) {
      const items = []
      for (const raw of value.slice(1, -1).split(",")) {
        const item = raw.trim()
        if (item !== "") items.push(unquote(item))
      }
      fields.set(name, items)
    } else {
      fields.set(name, unquote(value))
    }
  }
  return fields
}

function recordReasons(record) {
  const match = FRONTMATTER.exec(record)
  if (match === null) return [MISSING_FRONTMATTER]
  const fields = parseFrontmatter(match[1])
  let body = record.slice(match[0].length)
  if (body.startsWith("\n")) body = body.slice(1)
  body = body.trim()
  const reasons = []
  const length = Array.from(record).length
  if (length > RECORD_LIMIT) reasons.push(`record is ${length} characters; the limit is ${RECORD_LIMIT}`)
  const weight = fields.get("weight")
  const known = typeof weight === "string" && Object.hasOwn(WORD_LIMITS, weight)
  if (weight === "housekeeping") reasons.push("housekeeping sessions don't write a record; log lines are enough")
  else if (!known) reasons.push("weight must be major or normal")
  const outcome = fields.get("outcome")
  if (typeof outcome !== "string" || !OUTCOMES.includes(outcome)) {
    reasons.push("outcome must be one of " + OUTCOMES.join(", "))
  }
  for (const name of ["tickets", "repos", "prs"]) {
    if (fields.has(name) && !Array.isArray(fields.get(name))) {
      reasons.push(`${name} must be a list, e.g. ${name}: [PROJ-123]`)
    }
  }
  const tickets = fields.get("tickets")
  if (Array.isArray(tickets)) {
    const bad = tickets.filter((t) => !TICKET.test(t))
    if (bad.length > 0) reasons.push("not ticket keys: " + bad.join(", "))
  }
  if (body === "") {
    reasons.push("the record has no body")
  } else if (known) {
    const count = body.split(/\s+/).filter(Boolean).length
    const limit = WORD_LIMITS[weight]
    if (count > limit) reasons.push(`${weight} records are at most ${limit} words; this one has ${count}`)
  }
  return reasons
}

function noteReasons(ticket, sentence) {
  const reasons = []
  if (!TICKET.test(ticket)) reasons.push("ticket must look like PROJ-123")
  if (sentence === "") reasons.push("the note is empty")
  else if (sentence.includes("\n") || sentence.includes("\r")) reasons.push("the note must be one line")
  const length = Array.from(sentence).length
  if (length > NOTE_LIMIT) reasons.push(`the note is ${length} characters; the limit is ${NOTE_LIMIT}`)
  if (URL_START.test(sentence)) reasons.push("the note must not contain a URL")
  return reasons
}

function refusal(heading, reasons) {
  return heading + ":" + reasons.map((r) => "\n- " + r).join("")
}

// --- the actions ------------------------------------------------------------------------------------------------
// Each takes the session folder and the tool input and answers the message.

const ACTIONS = {
  agent_state_title(folder, input) {
    makeFolder(folder)
    const text = cleanText(input.text)
    if (text === "") return "ignored: empty text"
    const title = text.split(/\s+/).join(" ").slice(0, TITLE_LIMIT).trim()
    writeAtomic(path.join(folder, "title.txt"), title + "\n")
    return "title saved"
  },
  agent_state_summary(folder, input) {
    makeFolder(folder)
    const text = cleanText(input.text)
    if (text === "") return "ignored: empty text"
    writeAtomic(path.join(folder, "summary.txt"), text + "\n")
    return "summary saved"
  },
  agent_state_log(folder, input) {
    makeFolder(folder)
    const text = cleanText(input.text)
    if (text === "") return "ignored: empty text"
    const line = JSON.stringify({ ts: stamp().ts, text }) + "\n"
    fs.appendFileSync(path.join(folder, "log.jsonl"), line, { mode: 0o666 })
    return "logged"
  },
  agent_state_record(folder, input) {
    makeFolder(folder)
    const record = asText(input.text).replace(/\r\n/g, "\n").trim()
    const reasons = recordReasons(record)
    if (reasons.length > 0) return refusal("record not saved", reasons)
    writeAtomic(path.join(folder, "record.md"), record + "\n")
    return "record saved"
  },
  agent_state_release_note(folder, input) {
    const ticket = asText(input.ticket).trim()
    const sentence = asText(input.text).trim()
    const reasons = noteReasons(ticket, sentence)
    if (reasons.length > 0) return refusal("release note not saved", reasons)
    makeFolder(folder)
    const file = path.join(folder, "release-notes.json")
    let notes = null
    try { notes = JSON.parse(fs.readFileSync(file, "utf8")) } catch (e) { notes = null }
    if (notes === null || typeof notes !== "object" || Array.isArray(notes)) notes = {}
    const { ts, epoch } = stamp()
    notes[ticket] = { text: sentence, written_at: ts, epoch }
    writeAtomic(file, JSON.stringify(notes, null, 2) + "\n")
    return `release note saved for ${ticket}`
  },
  agent_state_done(folder) {
    makeFolder(folder)
    const { ts, epoch } = stamp()
    writeAtomic(path.join(folder, "done.json"), JSON.stringify({ ts, epoch, by: "agent" }) + "\n")
    return "marked done"
  },
}

// --- the plugin -------------------------------------------------------------------------------------------------

export default {
  id: "agent-tracker",
  async setup(ctx) {
    const parents = new Map() // session id as given -> whether it is a subagent's

    async function isSubagent(sessionID) {
      if (!parents.has(sessionID)) {
        let sub = false
        try {
          const session = await ctx.session.get({ sessionID })
          sub = Boolean(session && session.parentID)
        } catch (e) {
          sub = false
        }
        parents.set(sessionID, sub)
      }
      return parents.get(sessionID)
    }

    // The message to answer: a refusal for a subagent or bad id, else the action's.
    async function run(name, sessionID, input) {
      if (await isSubagent(sessionID)) return "ignored: subagent sessions are not tracked"
      const id = `${sessionID}`
      if (!SESSION_ID.test(id)) return "ignored: bad session id"
      try {
        return ACTIONS[name](path.join(stateDir(), "oc-" + id), input || {})
      } catch (e) {
        return `could not write tracker state: ${e && e.message}`
      }
    }

    await ctx.tool.transform((editor) => {
      for (const tool of TOOLS) {
        editor.add({
          name: tool.name,
          description: tool.description,
          input: tool.input,
          execute: async (input, context) => ({ content: await run(tool.name, context && context.sessionID, input) }),
        })
      }
    })
    await ctx.command.transform((editor) => {
      editor.add({
        name: "done",
        description: "Tell the agent tracker this session is finished",
        execute: async ({ sessionID } = {}) => {
          await run("agent_state_done", sessionID, {})
        },
      })
    })
  },
}

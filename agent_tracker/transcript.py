"""Background work in a Claude Code transcript (R-SES-46 to R-SES-57): count launches not yet reported back."""
import json
import re

_BLOCK = re.compile(r"<task-notification>(.*?)</task-notification>")
_STATUS = re.compile(r"<status>(.*?)</status>", re.DOTALL)
_TASK_ID = re.compile(r"<task-id>(.*?)</task-id>", re.DOTALL)
_TOOL_USE_ID = re.compile(r"<tool-use-id>(.*?)</tool-use-id>", re.DOTALL)
_LINE_END = re.compile(r"\r\n|\n|\r")
_WORD_STATUS = re.compile(r"[A-Za-z_]+")
_WF_TOKEN = re.compile(r"\bwf_[A-Za-z0-9-]+")
_ID_KEY = re.compile(r"(?:task|run|workflow)_?id", re.IGNORECASE)
STOPPED = "Successfully stopped task"


def count_unresolved(path):
    """The number of background launches in the transcript at `path` with no report after them; 0 when the path is
    not a readable file."""
    if not isinstance(path, str) or not path:
        return 0
    try:
        with open(path, "rb") as f:
            text = f.read().decode("utf-8", errors="replace")
    except (OSError, ValueError):
        return 0
    return count_in_text(text)


def count_in_text(text):
    pending = []  # one set of ids per unresolved launch
    workflow_calls = set()
    for line in _LINE_END.split(text):
        obj = _parse_object(line)
        resolved = _report_ids(line)
        stop_id = _stopped_id(line, obj)
        if stop_id is not None:
            resolved.add(stop_id)
        if resolved:  # a line resolves only launches of earlier lines
            pending = [ids for ids in pending if not (ids & resolved)]
        if obj is not None:
            launch = _launch_ids(obj, workflow_calls)
            if launch:
                pending.append(launch)
            workflow_calls.update(_workflow_calls(obj))
    return len(pending)


def _parse_object(line):
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):
        return None
    return obj if isinstance(obj, dict) else None


def _report_ids(line):
    """Ids named by the counting `<task-notification>` blocks of the raw line (R-SES-52, R-SES-53)."""
    ids = set()
    if "<task-notification>" not in line:
        return ids
    for match in _BLOCK.finditer(line):
        block = match.group(1).replace("\\n", "\n")
        if not any(_WORD_STATUS.fullmatch(m.group(1).strip()) for m in _STATUS.finditer(block)):
            continue
        for pattern in (_TASK_ID, _TOOL_USE_ID):
            for m in pattern.finditer(block):
                value = m.group(1).strip()
                if value and "<" not in value and not any(c.isspace() for c in value):
                    ids.add(value)
    return ids


def _stopped_id(line, obj):
    """The task id of a successful TaskStop result line (R-SES-54), else None."""
    if obj is None or STOPPED not in line:
        return None
    result = obj.get("toolUseResult")
    if not isinstance(result, dict):
        return None
    task_id, message = result.get("task_id"), result.get("message")
    if isinstance(task_id, str) and isinstance(message, str) and message.startswith(STOPPED):
        return task_id
    return None


def _blocks(obj):
    message = obj.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [b for b in content if isinstance(b, dict)] if isinstance(content, list) else []


def _workflow_calls(obj):
    return {b["id"] for b in _blocks(obj)
            if b.get("type") == "tool_use" and b.get("name") == "Workflow" and isinstance(b.get("id"), str)}


def _launch_ids(obj, workflow_calls):
    """The ids of the one launch this line makes (R-SES-48 to R-SES-51), or an empty set."""
    result = obj.get("toolUseResult")
    results = [b for b in _blocks(obj) if b.get("type") == "tool_result" and isinstance(b.get("tool_use_id"), str)]
    if not results:
        return set()
    first = results[0]["tool_use_id"]
    if isinstance(result, dict):
        if result.get("status") == "async_launched":
            return {first} | {result[k] for k in ("agentId", "taskId") if isinstance(result.get(k), str)}
        if isinstance(result.get("resumedAgentId"), str):
            return {first, result["resumedAgentId"]}
    for block in results:
        if block["tool_use_id"] in workflow_calls and not block.get("is_error"):
            return {block["tool_use_id"]} | _workflow_ids(result)
    return set()


def _workflow_ids(result):
    if isinstance(result, dict):
        ids = {v for k, v in result.items() if isinstance(v, str) and _ID_KEY.fullmatch(k)}
        try:
            haystack = json.dumps(result)
        except (ValueError, TypeError, RecursionError):
            haystack = ""
    elif isinstance(result, str):
        ids, haystack = set(), result
    else:
        return set()
    return ids | set(_WF_TOKEN.findall(haystack))

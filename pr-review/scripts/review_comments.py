"""Compact thread index and lossless per-thread text view for GitCode PR comments."""

import re
from collections import Counter

COMMANDS = {
    "compile", "/compile", "/lgtm", "/approve", "/retest", "/check-cla", "/check-pr",
}


def _messages(root):
    yield root
    for reply in root.get("reply") or []:
        yield from _messages(reply)


def _author(note):
    return (note.get("user") or {}).get("login") or "?"


def _noise(note):
    author = _author(note).casefold()
    if author in {"ascend-robot", "atlasaccount"} or (note.get("user") or {}).get("type") == "Bot":
        return "机器人"
    body = (note.get("body") or "").strip()
    commands = [line.strip().casefold() for line in body.splitlines() if line.strip()]
    if commands and all(line in COMMANDS for line in commands):
        return "流程命令"
    # GitCode attributes change notices to the account that pushed the commit.
    if re.fullmatch(
        r"changed this line on \[[0-9a-f]+\]\(https://gitcode\.com/[^\s)]+\)"
        r"(?: view \[diff detail\]\(https://gitcode\.com/[^\s)]+\))?\.?",
        body,
    ):
        return "代码更新通知"
    return None


def _anchor(root):
    pos = root.get("diff_position") or {}
    parts = []
    for side, label in (("old", "旧侧"), ("new", "新侧")):
        path = pos.get(f"{side}_path")
        start = pos.get(f"start_{side}_line") or pos.get(f"{side}_line")
        end = pos.get(f"end_{side}_line")
        if start or end:
            lines = f"{start}-{end}" if start and end and start != end else str(start or end)
            parts.append(f"{label} {path + ':' if path else ''}{lines}")
        elif path:
            parts.append(f"{label} {path}")
    if not parts and pos.get("position_type"):
        parts.append(f"位置={pos['position_type']}")
    return " ".join(parts)


def _heading(root):
    fields = [f"#{root['id']}"]
    if root.get("resolved") is not None:
        fields.append("已标解决" if root["resolved"] else "未标解决")
    anchor = _anchor(root)
    if anchor:
        fields.append(anchor)
    return " ".join(fields)


def _preview(note):
    text = " ".join((note.get("body") or "").split())
    return text if len(text) <= 110 else text[:110] + "…[截断]"


def render_activity(comments):
    """Expose IDs and previews for the notices folded in the default view."""
    lines = []
    for root in comments:
        for note in _messages(root):
            kind = _noise(note)
            if kind:
                lines.append(f"[{note['id']}] {kind} {_author(note)} {note.get('created_at') or ''}  {_preview(note)}")
    return "\n".join(lines) or "没有折叠的流程记录。"


def render_comments(comments, *, thread=None):
    """Index human messages, or print one whole discussion by discussion or note ID."""
    lines = []
    counts = Counter()
    visible_threads = 0
    for root in comments:
        notes = list(_messages(root))
        if thread is not None:
            target = str(thread)
            ids = [root.get("discussion_id"), *(note.get("id") for note in notes)]
            if not any(value is not None and str(value) == target for value in ids):
                continue
            lines.append(_heading(root))
            if root.get("discussion_id"):
                lines.append(f"discussion_id={root['discussion_id']}")
            for note in notes:
                lines.append(f"[{note['id']}] {_author(note)} {note.get('created_at') or ''}")
                lines.append(note.get("body") or "")
            return "\n".join(lines)

        visible = []
        for note in notes:
            kind = _noise(note)
            if kind:
                counts[kind] += 1
                continue
            who = _author(note)
            when = note.get("created_at") or ""
            ident = "" if note is root else f" [{note['id']}]"
            visible.append(f"  {who}{ident} {when}  {_preview(note)}")
        if visible:
            visible_threads += 1
            lines.append(_heading(root))
            lines.extend(visible)

    if thread is not None:
        raise ValueError(f"找不到评论或讨论 ID {thread}")
    summary = f"讨论 {len(comments)}，含人工内容 {visible_threads}"
    if counts:
        summary += "。折叠 " + "、".join(f"{key} {count}" for key, count in counts.items())
    return "\n".join([summary, *lines])

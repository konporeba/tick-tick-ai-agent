"""Clean emails that arrive in the Inbox through TickTick's forward-by-email address.

TickTick turns an email into a task: the subject becomes the title, the body the
description. A forwarded email body carries your own signature, the forward header,
the sender's signature, legal disclaimers and the quoted thread below it.

Cleaning happens in code, before Claude sees the task, because the rewrite guards
reject any rewrite that drops a number or a link (and signatures are full of phone
numbers). What is kept:
  - your own note above the forward (minus your signature),
  - who sent it and when (one line),
  - the forwarded message itself, with its links and numbers,
and what is removed: signatures, "Sent from my iPhone", external-sender banners,
disclaimers, image placeholders and the quoted older thread.

The original text is kept in logs/changes.jsonl ("before"), so nothing is lost.
Meetings (forwarded invites) are never cleaned: their Teams block sits where a
signature would.
"""
from __future__ import annotations

import re

# Subject prefixes added by forwarding/replying (English, Polish, German, French Outlook)
_SUBJECT_PREFIX_RE = re.compile(r"^\s*(?:(?:fwd?|fw|pd|re|odp|wg|aw|tr)\s*:\s*)+", re.IGNORECASE)

# Header lines of a forwarded or quoted message
_FROM = r"(?:from|od|von|de)"
_HEADER_FIELD_RE = re.compile(
    r"^\s*\**(from|od|von|de|sent|date|data|wysłano|gesendet|envoyé|to|do|an|à|cc|dw|subject|temat|betreff|objet)\**\s*:",
    re.IGNORECASE,
)
_FROM_LINE_RE = re.compile(rf"^\s*\**{_FROM}\**\s*:\s*(.+)$", re.IGNORECASE)
_DATE_LINE_RE = re.compile(r"^\s*\**(?:sent|date|data|wysłano|gesendet|envoyé)\**\s*:\s*(.+)$", re.IGNORECASE)
_SUBJECT_LINE_RE = re.compile(r"^\s*\**(?:subject|temat|betreff|objet)\**\s*:", re.IGNORECASE)
_SEPARATOR_RE = re.compile(
    r"^\s*(?:-{3,}.*(?:forwarded|original|przekazana|oryginalna|weitergeleitet).*-{3,}|_{10,}|-{10,})\s*$",
    re.IGNORECASE,
)
_ON_WROTE_RE = re.compile(r"^\s*(?:on .+ wrote:|w dniu .+ napisał\w*:|am .+ schrieb .+:)\s*$", re.IGNORECASE)

# Signature and noise
_SIGNOFF_RE = re.compile(
    r"^\s*(?:best regards|kind regards|warm regards|regards|best wishes|cheers|br|"
    r"pozdrawiam(?: serdecznie)?|serdecznie pozdrawiam|z poważaniem|pozdrowienia|z wyrazami szacunku|"
    r"mit freundlichen grüßen|viele grüße|cordialement)\s*[,.!]?\s*$",
    re.IGNORECASE,
)
_MOBILE_RE = re.compile(
    r"^\s*(?:sent from my \w+|get outlook for \w+|wysłane z (?:mojego )?\w+.*|"
    r"von meinem \w+ gesendet|envoyé de mon \w+)\s*$",
    re.IGNORECASE,
)
_BANNER_RE = re.compile(
    r"(?:caution|external email|ostrzeżenie|uwaga)\b.*(?:outside|external|zewnętrzn|spoza)",
    re.IGNORECASE,
)
_DISCLAIMER_RE = re.compile(
    r"confidential|intended (?:only )?for the (?:use of the )?(?:addressee|recipient)|"
    r"if you (?:are not|have received this)|poufn|przeznaczon\w* wyłącznie|"
    r"jeśli nie jesteś adresatem|vertraulich|dieser e-?mail",
    re.IGNORECASE,
)
_IMAGE_RE = re.compile(r"\[cid:[^\]]*\]|\[image\d*[^\]]*\]|<image\d*\.\w+>", re.IGNORECASE)
_MEETING_RE = re.compile(r"microsoft teams|join (?:the )?meeting|dołącz do spotkania|meeting id", re.IGNORECASE)

MAX_SIGNATURE_LINES = 15   # a sign-off is cut only when at most this many lines follow it


def clean_subject(title: str) -> str:
    """'FW: RE: Budżet Q1' -> 'Budżet Q1'."""
    cleaned = _SUBJECT_PREFIX_RE.sub("", title or "").strip()
    return cleaned or (title or "")


def looks_like_email(title: str, content: str) -> bool:
    """A forwarded or emailed task: a forward subject prefix, or a From/Sent/Subject header block."""
    if _SUBJECT_PREFIX_RE.match(title or ""):
        return True
    return _find_header(_lines(content)) is not None


def _lines(text: str) -> list[str]:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _find_header(lines: list[str], start: int = 0) -> tuple[int, int] | None:
    """(first line, line after Subject) of the first From:…Subject: block at or after start."""
    for i in range(start, len(lines)):
        if not _FROM_LINE_RE.match(lines[i]):
            continue
        j, fields = i, 0
        while j < len(lines) and j < i + 8 and _HEADER_FIELD_RE.match(lines[j]):
            fields += 1
            if _SUBJECT_LINE_RE.match(lines[j]):
                if fields >= 2:
                    begin = i - 1 if i > 0 and _SEPARATOR_RE.match(lines[i - 1]) else i
                    end = j + 1
                    while end < len(lines) and _HEADER_FIELD_RE.match(lines[end]):   # Gmail: To: after Subject:
                        end += 1
                    return begin, end
                break
            j += 1
    return None


def _cut_quoted(lines: list[str]) -> list[str]:
    """Drop the older thread: from the next header block, separator, 'On … wrote:' or '>' quote."""
    header = _find_header(lines)
    end = header[0] if header else len(lines)
    for i, line in enumerate(lines[:end]):
        if _ON_WROTE_RE.match(line) or _SEPARATOR_RE.match(line):
            end = i
            break
        if line.lstrip().startswith(">") and all(not l.strip() or l.lstrip().startswith(">") for l in lines[i:end]):
            end = i
            break
    return lines[:end]


def _cut_signature(lines: list[str]) -> list[str]:
    for i, line in enumerate(lines):
        if line.rstrip() == "--":   # the standard "-- " delimiter (trailing space stripped by some clients)
            return lines[:i]
    for i, line in enumerate(lines):
        if _SIGNOFF_RE.match(line):
            rest = [l for l in lines[i + 1:] if l.strip()]
            if len(rest) <= MAX_SIGNATURE_LINES:
                return lines[:i]
    return lines


def _cut_disclaimer(lines: list[str]) -> list[str]:
    """Drop a trailing disclaimer paragraph (and everything after it)."""
    paragraphs_start = [i for i, l in enumerate(lines) if l.strip() and (i == 0 or not lines[i - 1].strip())]
    for start in paragraphs_start:
        end = next((k for k in range(start, len(lines)) if not lines[k].strip()), len(lines))
        para = " ".join(lines[start:end])
        if _DISCLAIMER_RE.search(para) and start >= len(lines) // 3:
            return lines[:start]
    return lines


def _tidy(lines: list[str]) -> list[str]:
    out = []
    for line in lines:
        line = _IMAGE_RE.sub("", line).rstrip()
        if _MOBILE_RE.match(line) or _BANNER_RE.search(line):
            continue
        if not line.strip() and (not out or not out[-1].strip()):
            continue   # no leading or repeated blank lines
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    return out


def _clean_part(lines: list[str]) -> list[str]:
    return _tidy(_cut_disclaimer(_cut_signature(_cut_quoted(lines))))


def clean_body(content: str) -> str:
    """The email body without signatures, disclaimers, banners and the quoted thread."""
    lines = _lines(content)
    header = _find_header(lines)
    if header is None:
        return "\n".join(_clean_part(lines))

    own_note = _clean_part(lines[:header[0]])
    head = lines[header[0]:header[1]]
    sender = next((m.group(1).strip() for l in head if (m := _FROM_LINE_RE.match(l))), "")
    sent = next((m.group(1).strip() for l in head if (m := _DATE_LINE_RE.match(l))), "")
    forwarded = _clean_part(lines[header[1]:])

    parts = []
    if own_note:
        parts.append("\n".join(own_note))
    origin = "📧 " + " · ".join(p for p in (sender, sent) if p)
    parts.append("\n".join([origin] + forwarded) if forwarded else origin)
    return "\n\n".join(parts)


def clean(task: dict) -> tuple[str, str] | None:
    """(title, description) for an emailed Inbox task, or None when it isn't an email or
    must not be touched (a forwarded meeting invite, or nothing would be left)."""
    title, content = task.get("title", "") or "", task.get("content", "") or ""
    if not looks_like_email(title, content) or _MEETING_RE.search(content):
        return None
    body = clean_body(content)
    if not body.strip() and content.strip():
        return None
    new_title = clean_subject(title)
    if new_title == title and body == content:
        return None
    return new_title, body

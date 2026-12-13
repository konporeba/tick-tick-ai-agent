"""Read images attached to new tasks, so a task captured as a photo can be understood.

For each unprocessed task (not a meeting) the agent lists its attachments on TickTick's
MCP server. Images (JPEG, PNG, GIF, WebP, HEIC) are downloaded, turned upright, shrunk
to at most MAX_EDGE pixels and sent as JPEG to Claude, which writes down what they show
that the task is about (prompts/image_prompt.md). That text is added to the task's
description under IMAGE_HEADER before the normal tidy-up, so the title, list, priority
and time slot can use it, and the guards treat it as the user's own text.
"""
from __future__ import annotations

import base64
import io
import logging

import anthropic
import requests

from .agent import MODEL, _json_reply

logger = logging.getLogger(__name__)

IMAGE_HEADER = "📷 Z obrazu:"
IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "gif", "webp", "heic", "heif"}
MAX_IMAGES = 3                    # per task
MAX_DOWNLOAD = 25 * 1024 * 1024   # bytes
MAX_EDGE = 1568                   # pixels; larger images are scaled down by the API anyway
EFFORT = "low"

SCHEMA = {
    "type": "object",
    "properties": {"relevant": {"type": "boolean"}, "text": {"type": "string"}},
    "required": ["relevant", "text"],
    "additionalProperties": False,
}


class ImageUnreadable(RuntimeError):
    pass


def is_image(attachment: dict) -> bool:
    kind = (attachment.get("fileType") or "").lower()
    ext = (attachment.get("fileName") or "").rsplit(".", 1)[-1].lower()
    return kind.startswith("image") or kind in IMAGE_EXTENSIONS or ext in IMAGE_EXTENSIONS


def prepare(data: bytes) -> str:
    """Base64 JPEG, upright and at most MAX_EDGE pixels on its long side."""
    from PIL import Image, ImageOps
    try:
        import pillow_heif   # iPhone photos (HEIC); optional
        pillow_heif.register_heif_opener()
    except ImportError:
        pass
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        img.thumbnail((MAX_EDGE, MAX_EDGE))
        if img.mode != "RGB":
            img = img.convert("RGB")
        out = io.BytesIO()
        img.save(out, "JPEG", quality=85)
    except Exception as exc:
        raise ImageUnreadable(f"not a readable image ({exc})") from exc
    return base64.standard_b64encode(out.getvalue()).decode()


def download(url: str) -> bytes:
    resp = requests.get(url, timeout=60, stream=True)
    resp.raise_for_status()
    data = bytearray()
    for chunk in resp.iter_content(64 * 1024):
        data += chunk
        if len(data) > MAX_DOWNLOAD:
            raise ImageUnreadable("larger than 25 MB")
    return bytes(data)


def describe(client: anthropic.Anthropic, prompt: str, title: str, description: str,
             images_b64: list[str]) -> str | None:
    """What the images show that the task is about, or None when they add nothing."""
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b64}}
               for b64 in images_b64]
    task_text = f"Task title: {title or '(empty)'}\nTask description: {description or '(empty)'}"
    content.append({"type": "text", "text": task_text})
    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        system=[{"type": "text", "text": prompt, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": content}],
        output_config={"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
    )
    data = _json_reply(response, "Image reader")
    if data is None:
        raise ImageUnreadable("Claude returned no usable reply")
    text = (data.get("text") or "").strip()
    return text if data.get("relevant") and text else None


def with_image_text(description: str, text: str) -> str:
    block = f"{IMAGE_HEADER}\n{text}"
    return f"{description.rstrip()}\n\n{block}" if description.strip() else block


def read_task_images(mcp, client: anthropic.Anthropic, prompt: str, task: dict, project_id: str) -> str | None:
    """Text from the task's images, None when it has none worth adding.

    Raises when the task has images that couldn't be read (so the caller can retry later).
    """
    attachments = [a for a in mcp.attachments(project_id, task["id"]) if is_image(a)]
    if not attachments:
        return None
    usable = [a for a in attachments if a.get("downloadable", True)][:MAX_IMAGES]
    if not usable:
        raise ImageUnreadable("image attachments are not downloadable (TickTick Premium needed?)")
    images = []
    for a in usable:
        try:
            images.append(prepare(download(mcp.download_url(project_id, task["id"], a["id"]))))
        except ImageUnreadable as exc:
            logger.warning("Task %s: attachment %s skipped: %s", task["id"], a.get("fileName"), exc)
    if not images:
        raise ImageUnreadable("no attached image could be read")
    logger.info("Task %s: reading %d image(s).", task["id"], len(images))
    return describe(client, prompt, task.get("title", ""), task.get("content", "") or "", images)

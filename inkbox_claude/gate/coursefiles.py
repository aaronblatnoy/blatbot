"""Read a file the school's course-site connection downloaded: a rubric, the directions, a reading.

2026-12-13: asked to read a course's directions, a run downloaded the rubric with
bs_download_topic (a PDF saved in the connection's download folder) and then had no way to read it:
Read and Glob were outside its scope and the browser's evaluate was refused. It went on and claimed
the directions were followed.

read_course_file is a host tool, offered to every run that holds one of the Brightspace download
tools (the school scope the run already has). It reads only regular files inside the connection's
own download folder (workactions.download_roots, the folder the download tools write to), resolved
through symlinks; it is read-only and touches nothing on the course site: no browser, no submit, no
change. Text comes from the bot's own file reader (the other instance's reader under deploy/, through
filestore.extract: PDF, Word, PowerPoint, Excel and text; a scanned PDF through the vision model),
and a PDF's first pages also come back as pictures the model sees (that reader's pdf_page_images).

Why here and not as a new tool in the Brightspace server: that server also holds the browser and the
submit; a reader there would sit beside them, in its own repo and deploy. Here it is one confined
read of a folder, with the reader the bot already uses for the files people send it.
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TOOL = "mcp__host__read_course_file"
DOWNLOAD_TOOLS = ("bs_download_topic", "bs_download_assignment_files", "bs_download_course_content")
MAX_BYTES = 20 * 1024 * 1024
PAGE_CHARS = 12000
MAX_IMAGES = 4

DESCRIPTION = (
    "READ A FILE THE COURSE SITE DOWNLOADED (a rubric, the assignment's directions, a reading) after "
    "bs_download_topic or another bs_download tool saved it: its text, and for a PDF pictures of its first "
    "pages. Give the path (or the file name) the download tool returned. Read-only; only files in the course "
    "connection's download folder."
)
SCHEMA = {"type": "object", "required": ["file"], "properties": {
    "file": {"type": "string", "description": "the path or file name the download tool returned"},
    "offset": {"type": "integer", "description": "optional: character to start from, for a long file"},
    "pages": {"type": "array", "items": {"type": "integer"},
              "description": "optional: PDF page numbers to see as pictures (up to 4, within the first 10)"}}}
RULE = (
    "COURSE FILES. When the directions, a rubric or a reading are attached files on the course site, download "
    "them (bs_download_topic or the other bs_download tools) and read them with read_course_file before you "
    "follow them. Never say the directions were followed without having read them."
)


def offered(tools: Any) -> bool:
    """Whether a run holding these tools gets read_course_file: it can download from the course site."""
    return any(str(t).startswith("mcp__brightspace__") and str(t).split("__")[-1] in DOWNLOAD_TOOLS
               for t in (tools or []))


def roots() -> List[str]:
    from . import workactions
    try:
        return [os.path.realpath(r) for r in workactions.download_roots() if r]
    except Exception as exc:  # noqa: BLE001
        logger.warning("[coursefiles] could not resolve the download folder: %s", type(exc).__name__)
        return []


def _inside(path: str, dirs: List[str]) -> bool:
    return any(path == d or path.startswith(d + os.sep) for d in dirs)


def resolve(name: str, dirs: Optional[List[str]] = None) -> Tuple[Optional[str], str]:
    """(the real path of the file asked for inside the download folder, or None, and why not)."""
    dirs = roots() if dirs is None else [os.path.realpath(d) for d in dirs]
    if not dirs:
        return None, "The course connection's download folder is not known here, so no course file can be read."
    name = str(name or "").strip().strip("`'\"")
    if not name:
        return None, "Give the path or the file name the download tool returned."
    if os.path.isabs(name) or name.startswith("~"):
        real = os.path.realpath(os.path.expanduser(name))
        if not _inside(real, dirs):
            return None, "Only files in the course connection's download folder can be read here."
        if not os.path.isfile(real):
            return None, "No such file in the download folder. Use the path the download tool returned."
        return real, ""
    base = os.path.basename(name)
    found: List[str] = []
    for d in dirs:
        for root, _dirs, files in os.walk(d):
            if base in files:
                real = os.path.realpath(os.path.join(root, base))
                if _inside(real, dirs) and os.path.isfile(real):
                    found.append(real)
    if not found:
        return None, "No file by that name in the download folder. Download it first, then use the path it returns."
    found.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    return found[0], ""


def _reader() -> Any:
    from .. import chatfiles
    return chatfiles._file_reader()


async def read(args: Dict[str, Any]) -> Tuple[str, List[bytes]]:
    """read_course_file: (the text, page pictures for a PDF)."""
    import asyncio
    path, why = resolve(str((args or {}).get("file") or ""))
    if path is None:
        return why, []
    size = os.path.getsize(path)
    if size > MAX_BYTES:
        return f"{os.path.basename(path)} is {size // 1048576} MB, over the {MAX_BYTES // 1048576} MB this reads.", []
    with open(path, "rb") as fh:
        data = fh.read()
    name = os.path.basename(path)
    from .. import filestore
    try:
        text = (await filestore.extract(name, data)).strip()
    except Exception as exc:  # noqa: BLE001
        logger.info("[coursefiles] could not read %s: %s", name, type(exc).__name__)
        text = ""
    images: List[bytes] = []
    if name.lower().endswith(".pdf") and data.startswith(b"%PDF"):
        try:
            pages = await asyncio.to_thread(_reader().pdf_page_images, data)
            asked = [int(p) for p in (args or {}).get("pages") or [] if str(p).isdigit() and 0 < int(p) <= len(pages)]
            images = [pages[p - 1] for p in (asked or list(range(1, len(pages) + 1)))][:MAX_IMAGES]
        except Exception as exc:  # noqa: BLE001
            logger.info("[coursefiles] no page pictures for %s: %s", name, type(exc).__name__)
    if not text and not images:
        return f"{name} has no readable text.", []
    try:
        offset = max(0, int((args or {}).get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0
    page = text[offset:offset + PAGE_CHARS]
    head = f"{name}. Characters {offset} to {offset + len(page)} of {len(text)}."
    tail = (f"\n(continues: call read_course_file with offset {offset + len(page)})"
            if offset + len(page) < len(text) else "\n(end of file)")
    if images:
        tail += f"\nPictures of its first {len(images)} page{'s' if len(images) > 1 else ''} follow."
    logger.info("[coursefiles] read %s (%d characters, %d pictures)", name, len(text), len(images))
    return head + "\n\n" + page + tail, images

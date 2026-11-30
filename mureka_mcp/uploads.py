"""Explicit media input for the soundtrack, remix and extension tools."""

import mimetypes
import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from .client import api_request, error_result


async def upload_file(
    purpose: Literal["soundtrack", "remix", "audio"],
    file_path: str | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    """Upload one user-selected file or HTTP(S) URL and return its Mureka file ID.

    Use soundtrack for an image/video, remix for Remix audio, or audio for song
    extension or transcription. The user must select the media to send. This tool only uploads
    the input. Call a creation tool separately when requested.
    """
    if purpose not in ("soundtrack", "remix", "audio") or bool(file_path) == bool(url):
        return error_result("invalid_input", "Choose one purpose and exactly one file_path or url.")

    form = {"purpose": (None, purpose)}
    if url:
        try:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
                raise ValueError
        except ValueError:
            return error_result("invalid_input", "Supply an HTTP(S) media URL without credentials.")
        form["url"] = (None, url)
        result = await api_request("POST", "/v1/files/upload", "upload", files=form)
    else:
        path = Path(file_path).expanduser()
        if not path.is_absolute():
            base = os.getenv("MUREKA_MCP_BASE_PATH")
            if not base:
                return error_result("invalid_input", "Use an absolute path or set MUREKA_MCP_BASE_PATH.")
            path = Path(base).expanduser() / path
        extensions = (
            {".mp4", ".mov", ".avi", ".mkv", ".webm", ".jpg", ".jpeg", ".png", ".webp"}
            if purpose == "soundtrack" else {".mp3", ".m4a"}
        )
        if path.suffix.lower() not in extensions:
            return error_result("invalid_input", f"Supported formats for {purpose}: {', '.join(sorted(extensions))}.")
        try:
            if not path.is_file():
                return error_result("invalid_input", "Choose a readable media file.")
            with path.open("rb") as media:
                if os.fstat(media.fileno()).st_size > 10 * 1024 * 1024:
                    return error_result("invalid_input", "Direct uploads are limited to 10 MB. Use a media URL for larger soundtracks.")
                media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                form["file"] = (path.name, media, media_type)
                result = await api_request("POST", "/v1/files/upload", "upload", files=form)
        except (OSError, ValueError):
            return error_result("invalid_input", "Could not read the selected file.")

    if result.get("error_code"):
        return result
    if not isinstance(result.get("id"), str) or not result["id"].strip():
        return error_result("technical_failure", "The upload response did not include a file ID.")
    return result

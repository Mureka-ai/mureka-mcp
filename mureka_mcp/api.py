"""Local stdio tools for the Mureka API."""

import os
import re
import sqlite3
import tempfile
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import unquote, urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent
from pydantic import Field

from . import client, journal
from .uploads import upload_file


class MurekaServer(FastMCP):
    async def call_tool(self, name: str, arguments: dict):
        result = await super().call_tool(name, arguments)
        # FastMCP serializes dict-returning tools as (text content, structured
        # content). Preserve both so clients can inspect a failed task's receipt.
        if isinstance(result, tuple):
            content, structured = result
            if structured.get("error_code"):
                return CallToolResult(content=content, structuredContent=structured, isError=True)
        return result


mcp = MurekaServer("Mureka")
mcp.tool()(upload_file)

SongModel = Literal["auto", "mureka-7.6", "mureka-o2", "mureka-8", "mureka-9", "mureka-9.5"]
InstrumentalModel = Literal["auto", "mureka-7.6", "mureka-8", "mureka-9", "mureka-9.5"]
TaskKind = Literal["song", "prompt_song", "instrumental", "soundtrack", "remix", "extend"]
Count = Annotated[int, Field(ge=1, le=3)]
Duration = Annotated[int, Field(ge=120, le=300)]
Style = Literal["pop", "rock", "jazz", "r&b", "edm", "ambient", "folk", "latin", "k-pop", "j-pop", "house", "gospel", "lo-fi"]


def _payload(**fields) -> dict:
    return {name: value for name, value in fields.items() if value is not None}


def _one_source(*sources: str | None) -> bool:
    supplied = [value for value in sources if value is not None]
    return len(supplied) == 1 and bool(supplied[0].strip())


def _invalid(detail: str) -> dict:
    return client.error_result("invalid_input", detail)


def _web_url(value) -> bool:
    if not isinstance(value, str):
        return False
    try:
        url = urlsplit(value)
        return url.scheme in {"http", "https"} and bool(url.hostname) and url.username is None
    except ValueError:
        return False


def _local_path(value: str) -> Path:
    path = Path(value).expanduser()
    base = os.getenv("MUREKA_MCP_BASE_PATH")
    return Path(base).expanduser() / path if base and not path.is_absolute() else path


def _output_directory(value: str | None) -> Path:
    path = _local_path(value) if value else Path.home() / "Desktop"
    path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir() or not os.access(path, os.W_OK):
        raise OSError("Output directory is not writable")
    return path


async def _download(http: httpx.AsyncClient, url: str, directory: Path) -> str:
    if not _web_url(url):
        raise ValueError("Unsupported result URL")
    raw_name = unquote(urlsplit(url).path.split("/")[-1])
    name = re.sub(r"[^\w. -]", "_", raw_name).strip(". ")[:160] or "audio.mp3"
    # Only expose a completed file. Exclusive linking avoids overwriting another
    # download or a pre-existing user file with the same name.
    with tempfile.NamedTemporaryFile(dir=directory) as temporary:
        async with http.stream("GET", url) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes():
                temporary.write(chunk)
        temporary.flush()
        path = directory / name
        index = 1
        while True:
            try:
                os.link(temporary.name, path)
                return str(path.absolute())
            except FileExistsError:
                index += 1
                path = directory / f"{Path(name).stem}-{index}{Path(name).suffix}"


async def _save_audio(result: dict, directory: Path) -> dict:
    if result.get("status") != "succeeded" or result.get("error_code"):
        return result
    result["files"] = []
    try:
        # The result URL is a media resource. Never forward the account's API headers.
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as http:
            for url in result["result_urls"]:
                result["files"].append(await _download(http, url, directory))
    except (httpx.HTTPError, OSError, ValueError):
        result["download_error"] = "Audio could not be saved. Use the result URLs or query the same task ID."
    return result


async def _generate_audio(path: str, payload: dict, capability: str,
                          wait: bool, output_directory: str | None) -> dict:
    if not wait:
        return await client.submit_task(path, payload, capability, wait=False)
    try:
        directory = _output_directory(output_directory)
    except (OSError, RuntimeError, ValueError):
        return _invalid("Choose a writable output_directory for saved audio.")
    result = await client.submit_task(path, payload, capability, wait=True)
    return await _save_audio(result, directory)


@mcp.tool()
async def generate_lyrics(prompt: str) -> dict[str, Any]:
    """Generate a title and lyrics from a prompt in one paid API call."""
    if not prompt.strip():
        return _invalid("Provide a nonempty lyrics prompt.")
    result = await client.request_result("/v1/lyrics/generate", {"prompt": prompt}, "lyrics")
    if not result.get("error_code") and not result.get("lyrics"):
        return client.error_result("technical_failure", "No lyrics returned. Check your account before retrying.")
    return result


@mcp.tool()
async def generate_song(lyrics: str, prompt: str = "", output_directory: str | None = None,
                        model: SongModel = "auto", wait: bool = True,
                        n: Count | None = None, duration: Duration | None = None) -> dict[str, Any]:
    """Generate a song from supplied lyrics. Each output is billable (set n=1 for one, API default 2, max 3).
    Duration in seconds requires V9.5. By default wait and save audio to output_directory
    or Desktop. Use wait=false for an immediate receipt. Resume with query_task.
    """
    if not lyrics.strip() or len(lyrics) > 5000 or len(prompt) > 1024:
        return _invalid("Provide lyrics (1–5000 characters) and a style prompt of at most 1024 characters.")
    if duration is not None and model not in {"auto", "mureka-9.5"}:
        return _invalid("A target duration requires mureka-9.5.")
    payload = _payload(lyrics=lyrics, prompt=prompt, model=model, n=n, duration=duration)
    return await _generate_audio("/v1/song/generate", payload, "song", wait, output_directory)


@mcp.tool()
async def generate_song_from_prompt(prompt: str, model: SongModel = "mureka-9.5", wait: bool = True,
                                    styles: list[Style] | None = None, n: Count | None = None,
                                    duration: Duration | None = None) -> dict[str, Any]:
    """Generate a song directly from a creative prompt in one paid operation.
    Each output is billable (set n=1 for one, API default 2, max 3). Duration in seconds requires V9.5.
    Returns a task receipt and, when complete, audio URLs.
    """
    if not prompt.strip() or len(prompt) > 2000:
        return _invalid("Provide a song prompt of 1–2000 characters.")
    if duration is not None and model not in {"auto", "mureka-9.5"}:
        return _invalid("A target duration requires mureka-9.5.")
    payload = _payload(prompt=prompt, styles=styles, model=model, n=n, duration=duration)
    return await client.submit_task("/v1/song/easy-generate", payload, "prompt_song", wait=wait)


@mcp.tool()
async def generate_instrumental(prompt: str = "", output_directory: str | None = None,
                                model: InstrumentalModel = "auto", wait: bool = True,
                                n: Count | None = None, duration: Duration | None = None) -> dict[str, Any]:
    """Generate instrumental music from a style prompt. Each output is billable (set n=1 for one, API default 2, max 3).
    Duration in seconds requires V9.5. By default wait and save audio to output_directory
    or Desktop. Use wait=false for an immediate receipt. Resume with query_task.
    """
    if not prompt.strip() or len(prompt) > 1024:
        return _invalid("Provide an instrumental prompt of 1–1024 characters.")
    if duration is not None and model not in {"auto", "mureka-9.5"}:
        return _invalid("A target duration requires mureka-9.5.")
    payload = _payload(prompt=prompt, model=model, n=n, duration=duration)
    return await _generate_audio("/v1/instrumental/generate", payload, "instrumental", wait, output_directory)


@mcp.tool()
async def generate_soundtrack(image_id: str | None = None, video_id: str | None = None,
                              prompt: str = "", model: InstrumentalModel = "auto", wait: bool = True,
                              n: Count | None = None, audio_start: int | None = None,
                              audio_end: int | None = None) -> dict[str, Any]:
    """Score one uploaded image or video (upload purpose soundtrack). Each output is billable
    (set n=1 for one, API default 2, max 3). Optional audio_start/end are in milliseconds, minimum segment 3 s.
    Returns a task receipt and final URLs.
    """
    if not _one_source(image_id, video_id):
        return _invalid("Supply exactly one soundtrack image_id or video_id.")
    if len(prompt) > 1024:
        return _invalid("The soundtrack prompt must be at most 1024 characters.")
    if audio_start is not None and audio_start < 0:
        return _invalid("audio_start must be nonnegative.")
    if audio_end is not None and audio_end - (audio_start or 0) < 3000:
        return _invalid("Provide a soundtrack segment of at least 3000 milliseconds.")
    payload = _payload(image_id=image_id, video_id=video_id, model=model, prompt=prompt, n=n,
                       audio_start=audio_start, audio_end=audio_end)
    return await client.submit_task("/v1/soundtrack/generate", payload, "soundtrack", wait=wait)


@mcp.tool()
async def stem_song(url: str,
                    model: Literal["audio-separation-1", "audio-separation-2", "audio-separation-3"] = "audio-separation-1") -> dict[str, Any]:
    """Separate an MP3/M4A URL into stems in one paid operation. Model 1 offers up to 5 WAV
    stems, model 2 up to 12 stems, model 3 vocals and accompaniment. Models 2 and 3 also
    support MIDI. Return the WAV archive and MIDI archive when supplied by the API.
    """
    if not _web_url(url) and not url.startswith("data:audio/"):
        return _invalid("Supply an HTTP(S) MP3/M4A URL or a base64 audio data URL.")
    result = await client.request_result("/v1/song/stem", {"url": url, "model": model}, "stem")
    if not result.get("error_code") and not _web_url(result.get("zip_url")):
        return client.error_result("technical_failure", "No stem archive returned. Check your account before retrying.")
    return result


@mcp.tool()
async def transcribe_song(song_id: str | None = None, upload_audio_id: str | None = None,
                          url: str | None = None, title: str | None = None) -> dict[str, Any]:
    """Transcribe a song to a MusicXML/PDF score and timed lyrics in a ZIP, in one paid call.
    Provide one recent song ID (last month), audio-purpose upload ID or MP3/WAV/M4A URL.
    URL input must be 10 s–10 min, up to 100 MB. Best for steady-tempo solo vocals.
    """
    if not _one_source(song_id, upload_audio_id, url):
        return _invalid("Supply exactly one song_id, upload_audio_id or url.")
    if url is not None and not _web_url(url):
        return _invalid("Supply an HTTP(S) audio URL.")
    if title is not None and len(title) > 50:
        return _invalid("The transcription title must be at most 50 characters.")
    payload = _payload(song_id=song_id, upload_audio_id=upload_audio_id, url=url, title=title)
    result = await client.request_result("/v1/song/transcribe", payload, "transcribe")
    if not result.get("error_code") and not _web_url(result.get("zip_url")):
        return client.error_result("technical_failure", "No score archive returned. Check your account before retrying.")
    return result


@mcp.tool()
async def remix_song(prompt: str, song_id: str | None = None, upload_audio_id: str | None = None,
                     model: Literal["mureka-8", "mureka-9.5"] = "mureka-9.5",
                     lyrics: str | None = None, wait: bool = True, n: Count | None = None) -> dict[str, Any]:
    """Remix one recent song ID (last month) or remix-purpose upload ID based on a prompt.
    V9.5 supports isolated vocals or accompaniment and instrumental inputs (10–480 s).
    V8 accepts full songs (10–350 s). Each output is billable (set n=1 for one, API default 2, max 3).
    Returns a task receipt and final audio URLs.
    """
    if not _one_source(song_id, upload_audio_id):
        return _invalid("Supply exactly one song_id or remix-purpose upload_audio_id.")
    if not prompt.strip() or len(prompt) > 1024 or (lyrics is not None and len(lyrics) > 5000):
        return _invalid("Provide a remix prompt (1–1024 characters) and up to 5000 characters of lyrics.")
    payload = _payload(prompt=prompt, song_id=song_id, upload_audio_id=upload_audio_id,
                       lyrics=lyrics, model=model, n=n)
    return await client.submit_task("/v1/song/remix", payload, "remix", wait=wait)


@mcp.tool()
async def extend_song(lyrics: str, extend_at: int, song_id: str | None = None, upload_audio_id: str | None = None,
                      model: Literal["mureka-7.6", "mureka-8"] = "mureka-7.6",
                      extend_type: Literal["head", "tail"] | None = None, wait: bool = True) -> dict[str, Any]:
    """Extend a recent song (last month) or audio-purpose upload using new lyrics, in one paid call.
    extend_at is milliseconds. V7.6 supports tail extension at 8000–420000 ms.
    V8 requires an explicit head or tail direction. Returns a task receipt and final audio URLs.
    """
    if not _one_source(song_id, upload_audio_id):
        return _invalid("Supply exactly one song_id or audio-purpose upload_audio_id.")
    if not lyrics.strip() or len(lyrics) > 3000 or extend_at < 0:
        return _invalid("Supply 1–3000 characters of lyrics and a nonnegative extend_at in milliseconds.")
    if model == "mureka-7.6" and (not 8000 <= extend_at <= 420000 or extend_type == "head"):
        return _invalid("V7.6 supports tail extension at 8000–420000 milliseconds.")
    if model == "mureka-8" and extend_type is None:
        return _invalid("Specify extend_type (head or tail) for V8.")
    payload = _payload(lyrics=lyrics, extend_at=extend_at, song_id=song_id, upload_audio_id=upload_audio_id,
                       model=model, extend_type=extend_type)
    return await client.submit_task("/v1/song/extend", payload, "extend", wait=wait)


@mcp.tool()
async def query_task(task_id: str, capability: TaskKind = "song", wait: bool = False,
                     output_directory: str | None = None) -> dict[str, Any]:
    """Check an existing task using the current key. Copy task_id and capability from its receipt.
    Use wait=true to poll the same task. Returns status, error or audio URLs. Set output_directory
    to download completed audio. Reading a task never submits or charges for another generation.
    """
    result = await client.query_task(task_id, capability, wait=wait)
    if output_directory is None or result.get("status") != "succeeded":
        return result
    try:
        directory = _output_directory(output_directory)
    except (OSError, RuntimeError, ValueError):
        return {**result, "download_error": "Choose a writable output_directory or use the result URLs."}
    return await _save_audio(result, directory)


@mcp.tool()
def list_recent_tasks(limit: int = 20) -> dict[str, Any]:
    """Recover up to 100 recent task IDs for the configured key and endpoint from this computer.
    Use query_task with a returned ID and capability to fetch the actual remote status.
    """
    if not 1 <= limit <= 100:
        return _invalid("limit must be between 1 and 100.")
    try:
        return {"tasks": journal.recent_tasks(limit)}
    except (OSError, sqlite3.Error):
        return client.error_result("technical_failure", "Local task history could not be read.")


@mcp.tool()
async def check_config() -> dict[str, Any]:
    """Check the configured API key with a read-only account request. No generation or charge."""
    return await client.check_config()


@mcp.tool()
def play_audio(input_file_path: str) -> TextContent:
    """Play a local WAV or MP3 file on the server computer. Requires local audio output."""
    path = _local_path(input_file_path)
    if not path.is_file():
        raise ValueError("Choose an existing local audio file.")
    import sounddevice as sd
    import soundfile as sf

    samples, rate = sf.read(path)
    sd.play(samples, rate)
    sd.wait()
    return TextContent(type="text", text=f"Successfully played audio file: {path}")


def main():
    """Run the local MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()

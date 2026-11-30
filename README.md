# Mureka MCP

<!-- mcp-name: io.github.skyworkai/mureka-mcp -->

[![PyPI](https://raw.githubusercontent.com/SkyworkAI/Mureka-mcp/refs/heads/master/assets/pypi_mureka.svg)](https://pypi.org/project/mureka-mcp)
[![Discord](https://raw.githubusercontent.com/SkyworkAI/Mureka-mcp/refs/heads/master/assets/discord_mureka.svg)](https://discord.com/invite/nwu9ANqAf5)
[![X](https://raw.githubusercontent.com/SkyworkAI/Mureka-mcp/refs/heads/master/assets/x_mureka.svg)](https://x.com/Mureka_AI)

Use your Mureka API account from Claude Desktop, Cursor or another local MCP client. Version **0.1.0** adds prompt-to-song, image/video soundtracks, stems, transcription, Remix and song extension. Task IDs let you retrieve work after a disconnect. The four tools from 0.0.13 keep their names and existing call arguments.

## Install and connect

Use Python 3.10+ and install uv, which provides `uvx`. Get a key for your own API account. Website membership and Gold apply only to the website. [uv installation](https://docs.astral.sh/uv/getting-started/installation/) · [Mureka API keys](https://platform.mureka.ai/apiKeys) · [Mureka billing FAQ](https://platform.mureka.ai/docs/en/faq.html)

**Claude Desktop**. Open Settings → Developer → Edit Config. Add the `Mureka` entry to the existing `mcpServers` object. For the local candidate, replace the path with the absolute path to this checkout or its locally built wheel. Keep your key in your private client configuration. Fully quit and reopen Claude Desktop. [Claude Desktop configuration](https://modelcontextprotocol.io/docs/develop/connect-local-servers)

```json
{
  "mcpServers": {
    "Mureka": {
      "command": "uvx",
      "args": ["--from", "/absolute/path/to/Mureka-mcp", "mureka-mcp"],
      "env": {
        "MUREKA_API_KEY": "<your-api-key>",
        "MUREKA_CLIENT_TYPE": "claude-desktop"
      }
    }
  }
}
```

**Cursor**. Put this entry in `~/.cursor/mcp.json` for your account or `.cursor/mcp.json` for one project. Set the key in the environment that launches Cursor, replace the checkout path, then reload the server and enable its tools. [Cursor configuration](https://cursor.com/docs/mcp)

```json
{
  "mcpServers": {
    "Mureka": {
      "type": "stdio",
      "command": "uvx",
      "args": ["--from", "/absolute/path/to/Mureka-mcp", "mureka-mcp"],
      "env": {
        "MUREKA_API_KEY": "${env:MUREKA_API_KEY}",
        "MUREKA_CLIENT_TYPE": "cursor"
      }
    }
  }
}
```

**Upgrading from 0.0.13**. Change only the launch command and arguments of your existing Mureka entry to keep its key, environment overrides and sibling servers. After PyPI publication, pin 0.1.0 with `uvx --from 'mureka-mcp==0.1.0' mureka-mcp` by setting `args` to `["--from", "mureka-mcp==0.1.0", "mureka-mcp"]`. If the client cannot find `uvx`, set `command` to its absolute executable path. [uv tool version selection](https://docs.astral.sh/uv/guides/tools/)

**Self-check**. Open the client's tool list. Ask “Call only `check_config` and show the connection status and package version.” A valid key returns `connected`, “Mureka is connected.” and “Mureka 已连接。” The check reads the billing endpoint once. Installation, tool discovery and configuration checks never create a generation task.

## Tools and costs

Choose the tool for the intended input. To score a video, upload it and pass its ID to `generate_soundtrack`. For background music from a description alone, use `generate_instrumental`. Each tool requests its own operation.

The following USD list prices were checked on 2026-11-30. Prices for songs are **per output**. For tools with `n`, the API defaults to two outputs and accepts one to three. Set `n=1` for one output. The rate for `auto` depends on the model selected by the API. Check current terms before submitting paid work. [Mureka pricing](https://platform.mureka.ai/pricing) · [API changelog](https://platform.mureka.ai/docs/en/changelog.html)

| Tool | Input and result | Accepted models and public USD price |
| --- | --- | --- |
| `generate_song` | Lyrics and optional style → audio choices (`n`) | Default `auto`. `mureka-9.5` $0.15/song. `mureka-8`, `mureka-9`, `mureka-o2` $0.045. `mureka-7.6` $0.03. |
| `generate_song_from_prompt` | Description → sung audio choices (`n`), one prompt-to-song request | Default `mureka-9.5` $0.50/song. `mureka-7.6`, `mureka-o2`, `mureka-8`, `mureka-9` $0.30. Also accepts `auto`. |
| `generate_instrumental` | Description → instrumental audio choices (`n`) | Default `auto`. `mureka-7.6` $0.03/track. `mureka-8`, `mureka-9` $0.045. `mureka-9.5` $0.15. |
| `generate_soundtrack` | One uploaded `image_id` or `video_id` → soundtrack choices (`n`) | Default `auto`. `mureka-7.6`, `mureka-8`, `mureka-9`, `mureka-9.5` $0.10/song. |
| `generate_lyrics` | Prompt → one title and full lyric | API-managed lyric model, $0.009/lyric. |
| `stem_song` | Audio URL → WAV stem archive and, for models 2/3 when available, MIDI archive | `audio-separation-1` (default, up to five stems) $0.06/song. `audio-separation-2` (up to twelve stems) $0.70. `audio-separation-3` (vocal/accompaniment) $0.20. |
| `transcribe_song` | One song ID, uploaded audio ID or URL → score archive with MusicXML, PDF and timed lyrics JSON | API-managed transcription model, $0.20/song. MIDI archives come from the separate stem operation. |
| `remix_song` | Style prompt and one song ID or uploaded Remix audio ID → remix choices (`n`) | `mureka-9.5` (default) $0.50/song, `mureka-8` $0.20. |
| `extend_song` | Continuation lyrics, position in milliseconds and one song ID or uploaded audio ID → extended audio | `mureka-7.6` (default) $0.036/song, `mureka-8` $0.10. The API has no output-count parameter for extension. |

| Supporting tool | Use |
| --- | --- |
| `upload_file` | Send one selected local file or HTTP(S) URL to Mureka and get its file ID. Use purpose `soundtrack` for images/video, `remix` for Remix audio, or `audio` for extension/transcription. Direct file uploads are capped at 10 MB. Use URL input for a larger supported soundtrack. |
| `check_config` | Verify that the configured key can access the account endpoint. |
| `query_task` | Read the original task by ID and capability. Set `wait=true` to poll that ID for a bounded time. |
| `list_recent_tasks` | Recover task IDs and capabilities recorded locally for the configured API URL and key. |
| `play_audio` | Play a local audio file on the machine's audio device. |

Check exact arguments in the client's tool schema. Stems and transcription return archive URLs directly and can be called independently. [File upload](https://platform.mureka.ai/docs/api/operations/post-v1-files-upload.html) · [Stem outputs](https://platform.mureka.ai/docs/api/operations/post-v1-song-stem.html) · [Transcription outputs](https://platform.mureka.ai/docs/api/operations/post-v1-song-transcribe.html)

## Recover a running task

1. For asynchronous tools, set `wait=false` to receive a receipt immediately. Save the returned `task_id` and `capability`. For example, ask “Generate one instrumental with this prompt, use `n=1`, and return the task ID without waiting.”
2. Call `query_task` with that pair to read the current status. An active task can return “Your task is still running. Check its status before trying again.” / “任务仍在处理中，请先查询状态再重试。” A local wait timeout leaves the submitted job running.
3. After a disconnect, call `list_recent_tasks`, select the original ID, then call `query_task` again. Each lookup uses the configured account's credentials and creates no new charge. If the connection broke before the server received an ID from the API, check your API account's activity before deciding whether to submit another paid request.
4. On success, open a URL from `result_urls` or inspect `choices` for individual audio formats. To save on recovery, pass `output_directory` to `query_task`. The original song and instrumental tools continue saving completed audio to the selected directory (default `~/Desktop`) when waiting. Closing the client does not cancel a submitted task. Deleting a downloaded file does not reverse its generation fee.

Receipts are stored in `$XDG_STATE_HOME/mureka-mcp/tasks.sqlite3`, defaulting to `~/.local/state/mureka-mcp/tasks.sqlite3`. They contain IDs, capabilities and a digest scoped to the API URL and key. Keys, prompts and media are excluded. You can also query a known task ID directly with a key authorized for that task.

## Configuration and troubleshooting

| Variable | Purpose |
| --- | --- |
| `MUREKA_API_KEY` | Key for the API account that pays for the operation. |
| `MUREKA_API_URL` | API base URL. Defaults to `https://api.mureka.ai`. Use a local mock and dummy key for testing. |
| `TIME_OUT_SECONDS` | Local polling window in seconds (default 60). Use a finite nonnegative number. |
| `MUREKA_MCP_BASE_PATH` | Base directory for relative media paths. |
| `MUREKA_CLIENT_TYPE` | Client identifier such as `claude-desktop` or `cursor`. Defaults to `unknown`. |
| `MUREKA_INTERNAL_TEST` | Set to `1` for internal traffic. Adds `X-Mureka-Internal-Test: true` for backend exclusion. |
| `MUREKA_LOCAL_TELEMETRY` | Set to `1` to log explicit connection-check events to local stderr. Off by default. |

| Condition | Action |
| --- | --- |
| Missing / invalid key | Set the key in the server's environment and reload. An invalid key reports “Invalid API key. Check your configuration.” / “API Key 无效，请检查配置。” |
| Insufficient balance | Top up the API account on the Mureka API platform. |
| Concurrency / rate limit | Check outstanding tasks and let them finish before starting more work. |
| Invalid input | Correct the indicated parameters before explicitly starting another operation. |
| Moderation rejection | Review the rejected content and task reason. |
| Technical failure / ambiguous submission | Keep the error and any task ID. Query that ID first. With no receipt, check account activity before submitting again. |

For startup errors check Claude Desktop's `~/Library/Logs/Claude/mcp-server-Mureka.log` on macOS or `%APPDATA%\Claude\logs\mcp-server-Mureka.log` on Windows. In Cursor check MCP server status and logs. [Mureka API errors](https://platform.mureka.ai/docs/en/error-codes.html)

## Release and verification

| Item for 0.1.0 | Status |
| --- | --- |
| Source checkout / local package | Use the checkout or a locally built wheel for testing. |
| PyPI distribution | Publication pending. After release, verify a clean install using the exact version pin above. |
| Official MCP Registry | Submission and listing pending. Match the entry and its PyPI package version to 0.1.0. Candidate metadata is in [server.json](server.json). |

From this checkout, run the regression suite through the installed stdio entry point and build the local distributions:

```sh
uv run --locked python -m unittest discover -s tests -v
uv build
```

The suite supplies its own temporary client homes, keys and loopback API. The build places a wheel and source archive in `dist/`.

Before recommending the release, verify discovery and every tool with an isolated client and mock API. Exercise upgrade from 0.0.13, a pending task across restart, repeated lookups, failed jobs, invalid keys, exhausted credit and concurrency limits. Record Claude Desktop and Cursor versions and actual client results separately. In case of a regression, pause the new-version recommendation and keep access to querying tasks from its new capabilities.

The API handles charging and reversals. Before release, the billing owner should confirm prices, per-call output counts (including extension), debit timing and failed-task reversals by capability. The platform's top-up refund policy covers credit purchases. Use task and billing records to confirm individual task settlements and reversals.

API requests carry `channel=direct`, `integration_type=local_mcp`, client type, package version, capability, and model when supplied. Opt-in local configuration events use `api_agent_connect_success` or `api_agent_connect_fail`. Backend confirmation of header ingestion, internal-test exclusion and the task-to-billing join is pending. Assess completed tasks, distinct API accounts, success rate, completion time by capability/model, and net charges after reversals over full 7- and 28-day windows. Exclude internal test traffic.

## OpenAI Agents SDK

In a clean Python environment, install the checkout alongside the SDK and run the example from the repository root. Its default action lists MCP tools locally and needs no API keys.

```sh
python -m pip install . openai-agents
python openapi_agents_example/main.py
```

To send an explicit request to an agent, configure `OPENAI_API_KEY` for the agent and `MUREKA_API_KEY` for Mureka, then add `--request "your request"`. This mode uses the model and can call paid Mureka tools. [Example source](openapi_agents_example/main.py)

Audio from the original demo is available to preview. [Sample 1](https://github.com/SkyworkAI/Mureka-mcp/raw/407ad955ab29c61e81b5d374e492ef8b1353c2f3/assets/16567807049729-9pi6MDiVqTavVUdjf54fmW.mp3) · [Sample 2](https://github.com/SkyworkAI/Mureka-mcp/raw/407ad955ab29c61e81b5d374e492ef8b1353c2f3/assets/16567807049729-D7WVCcxp77Prm8b15HSX1G.mp3)

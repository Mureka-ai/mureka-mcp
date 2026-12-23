"""Exercise the installed stdio server with isolated state and a loopback API."""

import asyncio
import json
import os
import sysconfig
import tempfile
import threading
import unittest
import wave
from contextlib import asynccontextmanager
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class MockAPI(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), RequestHandler)
        self.responses = {}
        self.requests = []
        self.unexpected = []
        self.url = f"http://127.0.0.1:{self.server_port}"

    def respond(self, method, path, payload, status=200, *, headers=None):
        self.responses.setdefault((method, path), []).append((status, payload, headers or {}))


class RequestHandler(BaseHTTPRequestHandler):
    def handle_request(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        content_type = self.headers.get("Content-Type", "")
        if content_type.startswith("multipart/form-data"):
            message = BytesParser(policy=email_policy).parsebytes(
                f"Content-Type: {content_type}\r\n\r\n".encode() + raw
            )
            body = {
                part.get_param("name", header="content-disposition"):
                (part.get_filename(), part.get_payload(decode=True))
                for part in message.iter_parts()
            }
        else:
            body = json.loads(raw) if raw else None
        self.server.requests.append((self.command, self.path, self.headers, body))
        queue = self.server.responses.get((self.command, self.path))
        if not queue:
            self.server.unexpected.append((self.command, self.path))
            self.send_error(404)
            return
        status, payload, headers = queue.pop(0)
        if isinstance(payload, threading.Event):
            payload.set()
            self.server.release_query.wait(timeout=10)
            payload = None
        if payload is None:  # Received the request, then disconnected without a response.
            self.close_connection = True
            return
        is_json = not isinstance(payload, bytes)
        data = json.dumps(payload).encode() if is_json else payload
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json" if is_json else "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = handle_request
    do_POST = handle_request

    def log_message(self, *args):
        pass


KEY = "test-only-no-billing"
ID = "1436211"
QUERY = f"/v1/song/query/{ID}"


class StdioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        storage = tempfile.TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.home = Path(storage.name)
        self.api = MockAPI()
        thread = threading.Thread(target=self.api.serve_forever, kwargs={"poll_interval": 0.025})
        thread.start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.api.shutdown)
        # Replace only the physical audio device. Decode the WAV using the installed library.
        (self.home / "sounddevice.py").write_text(
            "from pathlib import Path\n"
            "def play(data, samplerate):\n"
            "    assert len(data) == 32 and samplerate == 8000\n"
            "    Path('played').touch()\n"
            "def wait(): pass\n"
        )
        self.log = self.home / "server.log"
        self.file_url = self.api.url + "/audio/track.mp3"

    def tearDown(self):
        self.assertEqual(self.api.unexpected, [], "Unexpected API requests")
        self.assertEqual({k: len(v) for k, v in self.api.responses.items() if v}, {},
                         "Planned requests missing")

    @asynccontextmanager
    async def server(self, **settings):
        env = {
            "HOME": str(self.home), "USERPROFILE": str(self.home), "XDG_STATE_HOME": str(self.home / "state"),
            "PYTHONPATH": str(self.home), "MUREKA_API_URL": self.api.url,
            "MUREKA_API_KEY": KEY, "TIME_OUT_SECONDS": "2",
            "MUREKA_MCP_BASE_PATH": str(self.home), "MUREKA_CLIENT_TYPE": "fixture-client",
            "HTTP_PROXY": self.api.url, "HTTPS_PROXY": self.api.url, "NO_PROXY": "127.0.0.1,localhost",
            **settings,
        }
        scripts = Path(sysconfig.get_path("scripts"))
        command = scripts / ("mureka-mcp.exe" if os.name == "nt" else "mureka-mcp")
        params = StdioServerParameters(command=str(command), env=env, cwd=str(self.home))
        with self.log.open("a") as errors:
            async with stdio_client(params, errlog=errors) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session

    async def call(self, session, tool, arguments=None, *, expected_error=False):
        response = await session.call_tool(tool, arguments=arguments or {})
        self.assertEqual(response.isError, expected_error, f"{tool}: {response.content}")
        structured = getattr(response, "structuredContent", None)
        return structured if structured else json.loads(response.content[0].text)

    def respond_success(self, path=QUERY):
        self.api.respond("GET", path, {
            "id": ID, "status": "succeeded",
            "choices": [{"index": 0, "id": "song-1", "url": self.file_url}],
        })

    async def test_capability_matrix_and_discovery(self):
        tools = {
            "generate_song", "generate_song_from_prompt", "generate_instrumental",
            "generate_soundtrack", "remix_song", "extend_song", "generate_lyrics",
            "stem_song", "transcribe_song", "query_task", "list_recent_tasks",
            "check_config", "play_audio", "upload_file",
        }
        # Independent operation and model expectations, taken from the public API contract.
        cases = [
            ("generate_song", "/v1/song/generate", {"lyrics": "Verse", "model": "mureka-9.5", "n": 1, "duration": 120}, "mureka-9.5"),
            ("generate_song_from_prompt", "/v1/song/easy-generate", {"prompt": "Jazz"}, "mureka-9.5"),
            ("generate_instrumental", "/v1/instrumental/generate", {"prompt": "Piano"}, "auto"),
            ("generate_soundtrack", "/v1/soundtrack/generate", {"image_id": "542321"}, "auto"),
            ("remix_song", "/v1/song/remix", {"song_id": "71234", "prompt": "Folk"}, "mureka-9.5"),
            ("extend_song", "/v1/song/extend", {
                "upload_audio_id": "542321", "lyrics": "Coda", "extend_at": 12234,
            }, "mureka-7.6"),
        ]
        async with self.server() as session:
            listing = (await session.list_tools()).tools
            self.assertEqual({tool.name for tool in listing}, tools)
            self.assertTrue(all(tool.description and tool.inputSchema["type"] == "object" for tool in listing))
            common = {"auto", "mureka-7.6", "mureka-8", "mureka-9", "mureka-9.5"}
            song_models = common | {"mureka-o2"}
            models = {
                "generate_song": song_models, "generate_song_from_prompt": song_models,
                "generate_instrumental": common, "generate_soundtrack": common,
                "remix_song": {"mureka-8", "mureka-9.5"}, "extend_song": {"mureka-7.6", "mureka-8"},
                "stem_song": {"audio-separation-1", "audio-separation-2", "audio-separation-3"},
            }
            for tool in listing:
                if tool.name in models:
                    self.assertEqual(set(tool.inputSchema["properties"]["model"]["enum"]), models[tool.name])
            for tool, endpoint, inputs, model in cases:
                with self.subTest(tool=tool):
                    self.api.respond("POST", endpoint, {"id": ID, "status": "preparing"})
                    query = f"/v1/instrumental/query/{ID}" if tool == "generate_instrumental" else QUERY
                    self.respond_success(query)
                    download = tool in {"generate_song", "generate_instrumental"}
                    if download:
                        self.api.respond("GET", "/audio/track.mp3", b"audio fixture")
                    before = len(self.api.requests)
                    result = await self.call(session, tool, inputs)
                    self.assertEqual((result["task_id"], result["status"]), (ID, "succeeded"))
                    self.assertIn(self.file_url, result["result_urls"])
                    requests = self.api.requests[before:]
                    self.assertEqual([r[0] for r in requests], ["POST", "GET"] + ["GET"] * download)
                    headers, body = requests[0][2:]
                    for key, value in {**inputs, "model": model}.items():
                        self.assertEqual(body[key], value)
                    self.assertEqual(headers["Authorization"], f"Bearer {KEY}")
                    self.assertEqual(headers["X-Mureka-Channel"], "direct")
                    self.assertEqual(headers["X-Mureka-Integration-Type"], "local_mcp")
                    self.assertEqual(headers["X-Mureka-Version"], version("mureka-mcp"))
                    self.assertEqual(headers["X-Mureka-Client-Type"], "fixture-client")
                    if download:
                        path = Path(result["files"][0])
                        self.assertEqual(path.parent, self.home / "Desktop")
                        self.assertEqual(path.read_bytes(), b"audio fixture")
                        self.assertIsNone(requests[-1][2].get("Authorization"))

    async def test_lyrics_stems_and_transcription_are_independent(self):
        async with self.server() as session:
            self.api.respond("POST", "/v1/lyrics/generate", {"lyrics": "Verse", "title": "Rain"})
            lyrics = await self.call(session, "generate_lyrics", {"prompt": "Rain"})
            self.assertEqual((lyrics["title"], lyrics["lyrics"]), ("Rain", "Verse"))
            for model in ("audio-separation-1", "audio-separation-2"):
                response = {"zip_url": self.api.url + "/stems.zip"}
                if model == "audio-separation-2":
                    response["midi_zip_url"] = self.api.url + "/stems-midi.zip"
                self.api.respond("POST", "/v1/song/stem", response)
                result = await self.call(session, "stem_song", {"url": self.file_url, "model": model})
                for name, value in response.items():
                    self.assertEqual(result[name], value)
                if model == "audio-separation-1":
                    self.assertFalse(result.get("midi_zip_url"))
                self.assertEqual(self.api.requests[-1][3], {"url": self.file_url, "model": model})
            self.api.respond("POST", "/v1/song/transcribe", {"zip_url": self.api.url + "/score.zip"})
            result = await self.call(session, "transcribe_song", {"song_id": "1436211"})
            self.assertEqual(result["zip_url"], self.api.url + "/score.zip")
            self.assertEqual(self.api.requests[-1][3], {"song_id": "1436211"})

    async def test_check_config_is_read_only_and_distinguishes_key_errors(self):
        self.api.respond("GET", "/v1/account/billing", {"account_id": 123, "balance": 0})
        async with self.server() as session:
            connected = await self.call(session, "check_config")
            self.assertEqual(connected["status"], "connected")
            self.assertIn("Mureka is connected.", str(connected))
            self.assertIn("Mureka 已连接。", str(connected))
            self.api.respond("GET", "/v1/account/billing", {"error": {"message": "Unauthorized"}}, 401)
            invalid = await self.call(session, "check_config", expected_error=True)
            self.assertEqual(invalid["error_code"], "invalid_key")
            self.assertIn("Invalid API key. Check your configuration.", str(invalid))
        async with self.server(MUREKA_API_KEY="") as session:
            missing = await self.call(session, "check_config", expected_error=True)
            self.assertEqual(missing["error_code"], "missing_key")
        self.assertNotIn(KEY, str([connected, invalid, missing]))
        self.assertNotIn(KEY, self.log.read_text())
        self.assertNotIn("api_agent_connect_success", self.log.read_text())

    async def test_upload_file_and_url_are_multipart_only(self):
        fixture = self.home / "piano.mp3"
        fixture.write_bytes(b"piano fixture")
        async with self.server() as session:
            for inputs in ({"file_path": str(fixture)}, {"url": self.file_url}):
                self.api.respond("POST", "/v1/files/upload", {
                    "id": "542321", "purpose": "audio", "filename": "piano.mp3",
                })
                result = await self.call(session, "upload_file", {"purpose": "audio", **inputs})
                self.assertEqual(result["id"], "542321")
                fields = self.api.requests[-1][3]
                self.assertEqual(fields["purpose"][1], b"audio")
                if "file_path" in inputs:
                    self.assertEqual(fields["file"], ("piano.mp3", b"piano fixture"))
                    self.assertNotIn("url", fields)
                else:
                    self.assertEqual(fields["url"][1].decode(), self.file_url)
                    self.assertNotIn("file", fields)
            invalid = await self.call(session, "upload_file", {
                "purpose": "audio", "url": self.file_url, "file_path": str(fixture),
            }, expected_error=True)
            self.assertEqual(invalid["error_code"], "invalid_input")

    async def test_invalid_sources_and_models_never_create_tasks(self):
        cases = [
            ("generate_song", {"lyrics": "   "}),
            ("generate_soundtrack", {"image_id": "1", "video_id": "2"}),
            ("remix_song", {"prompt": "Folk"}),
            ("extend_song", {"lyrics": "next", "extend_at": 9000, "song_id": "1", "model": "mureka-9.5"}),
            ("transcribe_song", {"song_id": "1", "url": self.file_url}),
        ]
        async with self.server() as session:
            for name, inputs in cases:
                with self.subTest(tool=name):
                    result = await session.call_tool(name, inputs)
                    self.assertTrue(result.isError)
                    text = result.content[0].text
                    if name == "extend_song":  # Literal model enum is validated by the MCP SDK.
                        self.assertIn("mureka-7.6", text)
                        self.assertIn("model", text)
                    else:
                        self.assertEqual(json.loads(text)["error_code"], "invalid_input")
        self.assertEqual(self.api.requests, [])

    async def test_error_categories_and_unknown_submission_never_retry(self):
        async with self.server() as session:
            for status, reason, code in [
                (429, "You exceeded your current quota, please check your billing details", "insufficient_balance"),
                (429, "Rate limit reached for requests", "concurrency_limit"),
                (400, "Invalid Request", "invalid_input"),
                (503, "The engine is currently overloaded", "technical_failure"),
            ]:
                with self.subTest(code=code):
                    self.api.respond("POST", "/v1/song/generate", {"error": {"message": reason}}, status)
                    result = await self.call(session, "generate_song", {"lyrics": "Verse", "wait": False}, expected_error=True)
                    self.assertEqual(result["error_code"], code)
                    self.assertTrue(result["message"])
            self.api.respond("POST", "/v1/song/generate", None)
            result = await self.call(session, "generate_song", {"lyrics": "Verse", "wait": False}, expected_error=True)
            self.assertEqual(result["error_code"], "submission_unknown")
        self.assertEqual(len(self.api.requests), 5)

    async def test_failed_task_keeps_id_and_rejection_reason(self):
        self.api.respond("GET", QUERY, {
            "id": ID, "status": "failed", "failed_reason": "Content moderation rejected the lyrics",
        })
        async with self.server() as session:
            failed = await self.call(session, "query_task", {"task_id": ID, "capability": "song"}, expected_error=True)
            self.assertEqual((failed["task_id"], failed["status"]), (ID, "failed"))
            self.assertEqual(failed["error_code"], "moderation_rejected")
            self.assertTrue(failed["message"])

    async def test_failed_generation_without_reason_retains_distinct_support_ids(self):
        path = f"/v1/instrumental/query/{ID}"
        self.api.respond("POST", "/v1/instrumental/generate", {
            "id": ID, "status": "preparing", "trace_id": "submit-1",
        }, headers={"X-Request-ID": "create-1"})
        self.api.respond("GET", path, {
            "id": ID, "status": "failed", "trace_id": "lookup-1", "model": "mureka-9.5",
        })
        async with self.server() as session:
            failed = await self.call(session, "generate_instrumental", {
                "prompt": "Piano", "n": 1, "model": "mureka-9.5",
            }, expected_error=True)
        self.assertEqual((failed["status"], failed["task_id"]), ("failed", ID))
        self.assertEqual(failed["submission_ids"], {"trace_id": "submit-1", "request_id": "create-1"})
        self.assertEqual(failed["query_ids"], {"trace_id": "lookup-1"})
        self.assertIn("未提供原因", failed["message_zh"])
        self.assertNotIn("resume", failed)

    async def test_server_timeout_ends_polling_and_is_distinct_from_local_wait(self):
        self.api.respond("GET", QUERY, {
            "id": ID, "status": "timeouted", "trace_id": "lookup-final",
            "created_at": 1000, "finished_at": 2803, "model": "mureka-7.6",
        })
        async with self.server() as session:
            ended = await self.call(session, "query_task", {
                "task_id": ID, "capability": "extend", "wait": True,
            }, expected_error=True)
        self.assertEqual((ended["status"], ended["task_id"]), ("timeouted", ID))
        self.assertIn("服务端超时", ended["message_zh"])
        self.assertEqual(ended["query_ids"], {"trace_id": "lookup-final"})
        for key in ("submission_ids", "resume", "wait_timed_out"):
            self.assertNotIn(key, ended)
        self.assertEqual([r[:2] for r in self.api.requests], [("GET", QUERY)])

    async def test_submission_500_reports_only_available_safe_ids_without_retry(self):
        cases = [
            ("stem_song", "stem", {"url": self.file_url, "model": "audio-separation-2"}),
            ("transcribe_song", "transcribe", {"song_id": "777"}),
            ("remix_song", "remix", {"song_id": "777", "prompt": "Jazz", "wait": False}),
        ]
        async with self.server() as session:
            for tool, route, args in cases:
                self.api.respond("POST", "/v1/song/" + route, {
                    "error": {"message": "Server failure", "trace_id": "trace-" + route},
                }, 500, headers={"X-Request-ID": "req-" + route, "Set-Cookie": "secret-cookie"})
                failed = await self.call(session, tool, args, expected_error=True)
                self.assertEqual(failed["submission_ids"], {
                    "trace_id": "trace-" + route, "request_id": "req-" + route,
                })
                self.assertEqual((failed["http_status"], failed["submission_state"]), (500, "unknown"))
                self.assertNotIn("query_ids", failed)
                self.assertNotIn("secret-cookie", str(failed))
            self.api.respond("POST", "/v1/song/stem", {"trace_id": KEY}, 500,
                             headers={"X-Request-ID": "not an identifier"})
            failed = await self.call(session, "stem_song", {"url": self.file_url}, expected_error=True)
            self.assertNotIn("submission_ids", failed)
            self.assertNotIn(KEY, str(failed))
        self.assertEqual(len(self.api.requests), len(cases) + 1)

    async def test_failed_poll_never_reuses_a_previous_query_trace(self):
        self.api.respond("POST", "/v1/song/generate", {"id": ID, "status": "queued", "trace_id": "post-1"})
        self.api.respond("GET", QUERY, {"id": ID, "status": "running", "trace_id": "get-1"})
        self.api.respond("GET", QUERY, {"error": {"message": "Server error"}}, 500)
        async with self.server(TIME_OUT_SECONDS="5") as session:
            result = await self.call(session, "generate_song", {"lyrics": "Verse"}, expected_error=True)
        self.assertEqual(result["submission_ids"], {"trace_id": "post-1"})
        self.assertNotIn("query_ids", result)
        self.assertEqual(result["resume"]["arguments"]["task_id"], ID)
        self.assertEqual(result["http_status"], 500)

    async def test_lost_query_then_restart_and_read_only_recovery(self):
        self.api.respond("POST", "/v1/song/generate", {"id": ID, "status": "preparing"})
        self.api.respond("GET", QUERY, None)
        async with self.server() as session:
            receipt = await self.call(session, "generate_song", {"lyrics": "Verse"}, expected_error=True)
            self.assertEqual((receipt["task_id"], receipt["status"]), (ID, "preparing"))
        async with self.server(MUREKA_API_KEY="second-test-account") as other_account:
            tasks = await self.call(other_account, "list_recent_tasks")
            self.assertEqual(tasks["tasks"], [])
        async with self.server() as restarted:
            tasks = await self.call(restarted, "list_recent_tasks")
            self.assertIn(ID, [t["task_id"] for t in tasks["tasks"]])
            self.api.respond("GET", QUERY, {"id": ID, "status": "running"})
            running = await self.call(restarted, "query_task", {"task_id": ID, "capability": "song"})
            self.assertEqual(running["status"], "running")
            for _ in range(2):
                self.respond_success()
                result = await self.call(restarted, "query_task", {"task_id": ID, "capability": "song"})
                self.assertEqual(result["status"], "succeeded")
                self.assertIn(self.file_url, result["result_urls"])
        self.assertEqual([r[:2] for r in self.api.requests], [
            ("POST", "/v1/song/generate"), ("GET", QUERY), ("GET", QUERY), ("GET", QUERY), ("GET", QUERY),
        ])

    async def test_zero_wait_returns_pending_receipt(self):
        self.api.respond("POST", "/v1/song/generate", {"id": ID, "status": "preparing"})
        async with self.server(TIME_OUT_SECONDS="0") as session:
            result = await self.call(session, "generate_song", {"lyrics": "Verse"})
            self.assertEqual((result["task_id"], result["status"]), (ID, "preparing"))
            self.assertIn("Your task is still running.", str(result))
        self.assertEqual(len(self.api.requests), 1)
        self.assertEqual(self.api.requests[0][3]["model"], "auto")  # Existing 0.0.13 callers.

    async def test_local_playback_uses_no_api(self):
        path = self.home / "test.wav"
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 32, "NONE", "not compressed"))
            audio.writeframes(bytes(64))
        async with self.server() as session:
            response = await session.call_tool("play_audio", {"input_file_path": str(path)})
            self.assertFalse(response.isError, response.content)
        self.assertTrue((self.home / "played").is_file())
        self.assertEqual(self.api.requests, [])

    async def test_wait_polls_the_same_task_until_terminal(self):
        self.api.respond("GET", QUERY, {"id": ID, "status": "streaming"})
        self.respond_success()
        async with self.server(TIME_OUT_SECONDS="5") as session:
            result = await self.call(session, "query_task", {"task_id": ID, "capability": "song", "wait": True})
            self.assertEqual((result["task_id"], result["status"]), (ID, "succeeded"))
            self.assertEqual(result["result_urls"], [self.file_url])
        self.assertEqual([r[:2] for r in self.api.requests], [("GET", QUERY), ("GET", QUERY)])

    async def test_configuration_event_is_opt_in_and_contains_no_billing_details(self):
        self.api.respond("GET", "/v1/account/billing", {"account_id": 926523, "balance": 105753})
        self.api.respond("GET", "/v1/account/billing", {"unrelated": "response"})
        async with self.server(MUREKA_LOCAL_TELEMETRY="1", MUREKA_INTERNAL_TEST="1") as session:
            connected = await self.call(session, "check_config")
            self.assertEqual(connected["status"], "connected")
            self.assertTrue(connected["internal_test"])
            self.assertEqual(self.api.requests[-1][2]["X-Mureka-Internal-Test"], "true")
            malformed = await self.call(session, "check_config", expected_error=True)
            self.assertEqual(malformed["error_code"], "technical_failure")
        log = self.log.read_text()
        self.assertIn("api_agent_connect_success", log)
        self.assertIn("api_agent_connect_fail", log)
        self.assertNotIn("105753", log)
        self.assertNotIn("926523", log)
        self.assertNotIn(KEY, log)

    async def test_interrupted_client_recovers_before_receiving_submit_result(self):
        query_started = threading.Event()
        self.api.release_query = threading.Event()
        self.api.respond("POST", "/v1/song/generate", {"id": ID, "status": "preparing"})
        self.api.respond("GET", QUERY, query_started)
        try:
            async with self.server(TIME_OUT_SECONDS="30") as first:
                call = asyncio.create_task(first.call_tool("generate_song", {"lyrics": "Verse"}))
                try:
                    self.assertTrue(await asyncio.to_thread(query_started.wait, 5))
                finally:
                    call.cancel()
                    await asyncio.gather(call, return_exceptions=True)
        finally:
            self.api.release_query.set()
        # This client did not receive a receipt from the original call.
        self.respond_success()
        async with self.server() as restarted:
            tasks = (await self.call(restarted, "list_recent_tasks"))["tasks"]
            self.assertEqual(tasks, [{"task_id": ID, "capability": "song"}])
            result = await self.call(restarted, "query_task", tasks[0])
            self.assertEqual((result["status"], result["result_urls"]), ("succeeded", [self.file_url]))
        self.assertEqual([r[:2] for r in self.api.requests], [
            ("POST", "/v1/song/generate"), ("GET", QUERY), ("GET", QUERY),
        ])

    async def test_failed_download_preserves_paid_result_and_can_resume(self):
        self.api.respond("POST", "/v1/song/generate", {"id": ID, "status": "preparing"})
        self.respond_success()
        self.api.respond("GET", "/audio/track.mp3", b"unavailable", 503)
        directory = self.home / "tracks"
        directory.mkdir()
        original = directory / "track.mp3"
        original.write_bytes(b"existing user file")
        async with self.server() as session:
            first = await self.call(session, "generate_song", {"lyrics": "Verse", "output_directory": "tracks"})
            self.assertEqual((first["status"], first["task_id"]), ("succeeded", ID))
            self.assertEqual(first["result_urls"], [self.file_url])
            self.assertTrue(first["download_error"])
            self.assertEqual(list(directory.iterdir()), [original])
            self.respond_success()
            self.api.respond("GET", "/audio/track.mp3", b"new music")
            saved = await self.call(session, "query_task", {"task_id": ID, "output_directory": "tracks"})
            self.assertEqual(Path(saved["files"][0]).read_bytes(), b"new music")
            self.assertEqual(original.read_bytes(), b"existing user file")
        self.assertEqual(sum(r[0] == "POST" for r in self.api.requests), 1)

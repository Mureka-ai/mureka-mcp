"""Discover this local MCP server, or give a connected agent an explicit request."""

import argparse
import asyncio
import os
import sys

from agents import Agent, Runner
from agents.mcp import MCPServerStdio


async def main(request: str | None) -> None:
    # The server runs in this interpreter's environment. Install the desired
    # Mureka package alongside the SDK to select the server version.
    server_env = {
        name: value for name, value in os.environ.items()
        if name.startswith("MUREKA_") or name in {"TIME_OUT_SECONDS", "XDG_STATE_HOME"}
    }
    server_env.setdefault("MUREKA_CLIENT_TYPE", "openai-agents")
    async with MCPServerStdio(
        params={"command": sys.executable, "args": ["-m", "mureka_mcp"], "env": server_env},
        client_session_timeout_seconds=300,
    ) as server:
        if request is None:
            for tool in await server.list_tools():
                print(tool.name)
            return

        agent = Agent(
            name="Music Assistant",
            instructions=(
                "Use only the operations explicitly requested. A single musical "
                "output uses n=1 where supported. For an existing task, query its "
                "ID and capability. Never submit a replacement after a timeout."
            ),
            mcp_servers=[server],
        )
        result = await Runner.run(starting_agent=agent, input=request)
        print(result.final_output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--request",
        help="Run an OpenAI agent for this request. Model use and music operations can incur charges.",
    )
    asyncio.run(main(parser.parse_args().request))

# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==1.30.0"]
# ///

import argparse
import asyncio
import logging
import os
import sys
from urllib.parse import urlsplit

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PACKAGE = "git+https://github.com/Flagsmith/flagsmith.git@v2.295.2#subdirectory=mcp"
PROJECT_LIST_TOOL = "list_projects_in_organization"


async def verify(origin: str, token: str, organisation_id: int, project_id: int) -> None:
    server = StdioServerParameters(
        command="uvx",
        args=["--no-env-file", "--from", PACKAGE, "flagsmith-mcp"],
        env={
            "FLAGSMITH_API_URL": origin,
            "FLAGSMITH_API_TOKEN": token,
            "TRANSPORT": "stdio",
            "LOG_LEVEL": "CRITICAL",
        },
    )
    with open(os.devnull, "w") as server_log:
        async with asyncio.timeout(120), stdio_client(server, errlog=server_log) as streams:
            async with ClientSession(*streams) as session:
                connected = await session.initialize()
                if connected.serverInfo.name != "Flagsmith":
                    raise RuntimeError("The MCP server did not identify itself as Flagsmith.")
                catalogue = await session.list_tools()
                tool = next((item for item in catalogue.tools if item.name == PROJECT_LIST_TOOL), None)
                if tool is None or tool.annotations is None or tool.annotations.readOnlyHint is not True:
                    raise RuntimeError("The Flagsmith project listing tool was not advertised as read-only.")
                result = await session.call_tool(PROJECT_LIST_TOOL, {"id": organisation_id})
                if result.isError:
                    raise RuntimeError("The Flagsmith project listing call failed.")
                projects = (result.structuredContent or {}).get("result")
                if not isinstance(projects, list) or not any(
                    isinstance(item, dict) and item.get("id") == project_id for item in projects
                ):
                    raise RuntimeError("The Flagsmith project listing did not contain the expected project.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify official Flagsmith MCP project listing over stdio.")
    parser.add_argument("organisation_id", type=int)
    parser.add_argument("project_id", type=int)
    args = parser.parse_args()
    origin = os.environ.get("FLAGSMITH_API_URL", "")
    token = os.environ.get("FLAGSMITH_API_TOKEN", "")
    try:
        url = urlsplit(origin)
        is_https = url.scheme == "https"
        is_loopback_http = url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost", "::1"}
        if not ((is_https or is_loopback_http) and url.hostname and not url.username and not url.password):
            raise ValueError
        if url.path not in {"", "/"} or url.query or url.fragment:
            raise ValueError
    except ValueError:
        parser.error("Set FLAGSMITH_API_URL to an HTTPS origin or a loopback HTTP origin.")
    if not token:
        parser.error("Set FLAGSMITH_API_TOKEN to the organisation API key.")

    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(verify(origin, token, args.organisation_id, args.project_id))
    except Exception:
        print("Flagsmith MCP verification failed. Check the server, API key, organisation and project IDs.", file=sys.stderr)
        return 1
    print("Flagsmith MCP connected over stdio and returned the expected project.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

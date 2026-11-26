import asyncio
import threading
import unittest

import server


class McpResponsivenessTests(unittest.IsolatedAsyncioTestCase):
    async def test_blocking_tool_does_not_block_health_check(self):
        mcp = server.ThreadedFastMCP('test')
        started = threading.Event()
        release = threading.Event()

        @mcp.tool()
        def slow() -> str:
            started.set()
            release.wait(5)
            return 'done'

        @mcp.tool()
        def health() -> str:
            return 'ok'

        task = asyncio.create_task(mcp.call_tool('slow', {}))
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            result = await asyncio.wait_for(mcp.call_tool('health', {}), 2)
            self.assertEqual(result[1]['result'], 'ok')
        finally:
            release.set()
            await task

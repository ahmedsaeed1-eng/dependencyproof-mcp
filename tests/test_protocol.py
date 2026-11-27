import sys
import unittest
from pathlib import Path
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio(self):
        p = StdioServerParameters(
            command=sys.executable,
            args=["-m", "dependencyproof.server"],
            cwd=ROOT,
            env={"PYTHONDONTWRITEBYTECODE": "1"},
        )
        async with stdio_client(p) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = await client.list_tools()
                self.assertEqual([t.name for t in tools.tools], ["verify_dependencies"])
                self.assertTrue(tools.tools[0].annotations.readOnlyHint)
                response = await client.call_tool(
                    "verify_dependencies",
                    {
                        "manifest": "Pillow==10.4.0",
                        "format": "requirements.txt",
                        "imports": "import PIL",
                        "metadata": [{"name": "Pillow", "import_names": ["PIL"]}],
                    },
                )
                self.assertFalse(response.isError)
                self.assertEqual(
                    response.structuredContent["imports"][0]["status"], "declared"
                )
                response = await client.call_tool(
                    "verify_dependencies",
                    {"manifest": "{}{}", "format": "package.json"},
                )
                self.assertTrue(response.isError)

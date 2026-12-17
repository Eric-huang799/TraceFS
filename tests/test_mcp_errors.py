"""MCP error redaction tests; skipped when the optional MCP SDK is absent."""
import importlib.util
import time
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec("mcp"), "MCP SDK not installed")
class McpErrorTests(unittest.TestCase):
    def setUp(self):
        from tracefs.mcp_server import safe_error
        self.safe_error = safe_error

    def test_redacts_absolute_and_relative_paths_but_keeps_message(self):
        text = self.safe_error(ValueError(r"C:\secret\file.txt 不存在，时间 12:30"))
        self.assertNotIn("secret", text)
        self.assertIn("不存在", text)
        self.assertIn("12:30", text)
        relative = self.safe_error(ValueError(r"读取 sub\dir\file.txt 失败"))
        self.assertNotIn("sub", relative)
        self.assertIn("读取", relative)
        self.assertIn("失败", relative)
        posix = self.safe_error(ValueError("cannot read /home/user/private 文件"))
        self.assertNotIn("private", posix)
        self.assertIn("cannot read", posix)

    def test_empty_message_has_a_generic_fallback(self):
        self.assertIn("授权范围", self.safe_error(ValueError("   ")))


@unittest.skipUnless(importlib.util.find_spec("mcp"), "MCP SDK not installed")
class McpTimeoutTests(unittest.IsolatedAsyncioTestCase):
    class Scope:
        def invoke(self, operation, **args):
            return operation(**args)

    async def test_files_is_not_wrapped_in_a_total_timeout(self):
        from tracefs import mcp_server

        def files():
            time.sleep(0.15)
            return {"ok": True}

        with patch.object(mcp_server, "ARCHIVE_TIMEOUT", 0.05):
            result = await mcp_server.invoke_operation(self.Scope(), files)
        self.assertTrue(result["ok"])

    async def test_archive_has_an_mcp_timeout(self):
        from tracefs import mcp_server
        from mcp.server.fastmcp.exceptions import ToolError

        def archive():
            time.sleep(0.15)
            return {"ok": True}

        with patch.object(mcp_server, "ARCHIVE_TIMEOUT", 0.05):
            with self.assertRaises(ToolError):
                await mcp_server.invoke_operation(self.Scope(), archive)


if __name__ == "__main__":
    unittest.main()

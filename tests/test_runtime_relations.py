import unittest

from mcp_center.models import MCPServer
from mcp_center.runtime import _apply_wrapper_relations, _local_http_port


class WrapperRelationTests(unittest.TestCase):
    def test_only_local_http_urls_are_wrapper_candidates(self) -> None:
        self.assertEqual(_local_http_port("http://127.0.0.1:8787/mcp"), 8787)
        self.assertEqual(_local_http_port("https://localhost/mcp"), 443)
        self.assertEqual(_local_http_port("http://[::1]:9000/sse"), 9000)
        self.assertIsNone(_local_http_port("https://mcp.example.com/mcp"))
        self.assertIsNone(_local_http_port("ftp://127.0.0.1:21"))

    def test_local_http_listener_links_to_stdio_descendant(self) -> None:
        wrapper = MCPServer(
            name="postman-gateway",
            transport="http",
            url="http://127.0.0.1:8787/mcp",
            origin="config",
            status="online",
        )
        child = MCPServer(
            name="postman-mcp-server",
            transport="stdio",
            origin="process",
            status="running",
            pids=[201, 202],
        )
        unrelated = MCPServer(
            name="other-mcp",
            transport="stdio",
            origin="process",
            status="running",
            pids=[301],
        )

        _apply_wrapper_relations(
            [wrapper, child, unrelated],
            listening_by_port={8787: {100}},
            descendants_by_pid={100: {150, 201, 202}},
            memory_by_pid={100: 42.5},
        )

        self.assertEqual(wrapper.pids, [100])
        self.assertEqual(wrapper.memory_mb, 42.5)
        self.assertEqual(wrapper.wrapper_children, ["postman-mcp-server"])
        self.assertEqual(child.wrapped_by, ["postman-gateway"])
        self.assertEqual(unrelated.wrapped_by, [])

    def test_stdio_without_http_wrapper_stays_unchanged(self) -> None:
        child = MCPServer(
            name="standalone-mcp",
            transport="stdio",
            origin="process",
            status="running",
            pids=[201],
            detail="由运行进程自动发现",
        )

        _apply_wrapper_relations(
            [child],
            listening_by_port={},
            descendants_by_pid={},
        )

        self.assertEqual(child.wrapped_by, [])
        self.assertEqual(child.detail, "由运行进程自动发现")


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Offline tests for Sources/TVCore/ScriptAssets/agent/yingxia.py: proxy CONNECT and large replies.

Run: python3 Scripts/test-agent-script-proxy.py
"""
import hashlib, hmac, importlib.util, json, os, socket, sys, threading, unittest, urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path(os.environ.get("AGENT_SCRIPT", ROOT / "Sources/TVCore/ScriptAssets/agent/yingxia.py"))
KEY = "test-key-only"


def read_head(conn):
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            return None, {}
        buf += chunk
    head, _, _ = buf.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return lines[0], headers


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class AgentScriptTests(unittest.TestCase):
    def setUp(self):
        self.state = {"connect": 0, "app": 0, "connection_close": False, "truncate": True, "auth": None}
        self.app_port, self.proxy_port = free_port(), free_port()
        self.out = socket.socket()
        self.out.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.out.bind(("127.0.0.1", 0))
        self.out_port = self.out.getsockname()[1]
        self.out.close()
        self.servers = []
        self.servers.append(self.start_server(self.app_port, self.app_loop))
        self.servers.append(self.start_server(self.proxy_port, self.proxy_loop))
        self.saved = {k: os.environ.get(k) for k in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY", "YINGXIA_KEY", "YINGXIA_HOSTS", "YINGXIA_CABLE")}
        for k in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY", "http_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
            os.environ.pop(k, None)
        os.environ["https_proxy"] = "http://127.0.0.1:%d" % self.proxy_port
        os.environ["YINGXIA_KEY"] = KEY
        os.environ["YINGXIA_HOSTS"] = "http://127.0.0.1:%d/mcp" % self.app_port
        os.environ["YINGXIA_CABLE"] = "no"
        spec = importlib.util.spec_from_file_location("yingxia_agent", SCRIPT)
        self.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mod)
        self.mod.LAST[0] = self.mod.HOSTS[0]

    def tearDown(self):
        for k, v in self.saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        for srv in self.servers:
            srv.close()

    @staticmethod
    def start_server(port, handler):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(20)
        threading.Thread(target=lambda: AgentScriptTests.serve(srv, handler), daemon=True).start()
        return srv

    @staticmethod
    def serve(srv, handler):
        while True:
            try:
                conn, _ = srv.accept()
                threading.Thread(target=handler, args=(conn,), daemon=True).start()
            except OSError:
                return

    def app_loop(self, conn):
        try:
            while True:
                line, headers = read_head(conn)
                if not line:
                    return
                if headers.get("authorization") == "Signed":
                    conn.sendall(b"HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Signed nonce123\r\nContent-Length: 2\r\n\r\n{}")
                    continue
                payload = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": "tool_%03d" % i, "description": "d" * 200, "inputSchema": {"properties": {}}} for i in range(160)]}}).encode()
                sig = hmac.new(KEY.encode(), ("reply nonce123 " + hashlib.sha256(payload).hexdigest()).encode(), "sha256").hexdigest()
                self.state["app"] += 1
                self.state["connection_close"] = headers.get("connection", "").lower() == "close"
                head = ("HTTP/1.1 200 OK\r\nContent-Length: %d\r\nX-Signed: %s\r\n\r\n" % (len(payload), sig)).encode()
                if self.state["truncate"] and self.state["connection_close"] and len(payload) > 30000:
                    conn.sendall(head + payload[:20000])
                    return
                conn.sendall(head + payload)
        except OSError:
            pass
        finally:
            conn.close()

    def proxy_loop(self, conn):
        try:
            line, headers = read_head(conn)
            if not line or not line.startswith("CONNECT "):
                conn.sendall(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
                return
            self.state["connect"] += 1
            self.state["auth"] = headers.get("proxy-authorization")
            target = socket.create_connection(("127.0.0.1", self.app_port), source_address=("127.0.0.1", self.out_port))
            conn.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            def pipe(a, b):
                try:
                    while True:
                        data = a.recv(65536)
                        if not data:
                            break
                        b.sendall(data)
                except OSError:
                    pass
                finally:
                    try:
                        b.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
            threading.Thread(target=pipe, args=(conn, target), daemon=True).start()
            pipe(target, conn)
        except OSError:
            pass
        finally:
            conn.close()

    def test_remote_url_uses_https_proxy_connect(self):
        sock = self.mod.far("http://127.0.0.1:%d/mcp" % self.app_port)
        sock.close()
        self.assertGreaterEqual(self.state["connect"], 1)

    def test_large_tool_list_is_not_truncated(self):
        tools = self.mod.rpc("tools/list")["tools"]
        self.assertEqual(len(tools), 160)
        self.assertGreaterEqual(self.state["connect"], 1)
        self.assertFalse(self.state["connection_close"])

    def test_proxy_settings_and_no_proxy(self):
        os.environ["https_proxy"] = "http://user:pass@127.0.0.1:8080"
        p = self.mod.proxy_for("relay.example.com")
        self.assertEqual((p.hostname, p.port, p.username, p.password), ("127.0.0.1", 8080, "user", "pass"))
        os.environ["https_proxy"] = "127.0.0.1:8080"
        self.assertEqual(self.mod.proxy_for("relay.example.com").port, 8080)
        os.environ["no_proxy"] = "example.com, .local"
        self.assertIsNone(self.mod.proxy_for("a.example.com"))
        self.assertIsNone(self.mod.proxy_for("host.local"))
        self.assertIsNotNone(self.mod.proxy_for("relay.other.com"))
        os.environ.pop("no_proxy")
        os.environ["https_proxy"] = "socks5://127.0.0.1:1080"
        self.assertIsNone(self.mod.proxy_for("relay.example.com"))

    def test_proxy_refusal_reports_status(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]
        srv.listen(1)
        def deny():
            conn, _ = srv.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n")
            conn.close()
            srv.close()
        threading.Thread(target=deny, daemon=True).start()
        os.environ["https_proxy"] = "http://127.0.0.1:%d" % port
        with self.assertRaises(OSError) as caught:
            self.mod.tunnel("relay.example.com", 443, self.mod.proxy_for("relay.example.com"))
        self.assertIn("407", str(caught.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)

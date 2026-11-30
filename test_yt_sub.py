import json, socket, struct, sys, tempfile, threading, time, unittest, urllib.parse, urllib.request
from pathlib import Path
import yt_sub
class TestPythonV61(unittest.TestCase):
    def test_sound_tag_cleanup(self):
        self.assertEqual(yt_sub.clean_text("[Music]"), "")
        self.assertEqual(yt_sub.clean_text("♪ Welcome [Applause] everyone! ♪"), "Welcome everyone!")
        self.assertEqual(yt_sub.clean_text("The music is nice."), "The music is nice.")
    def test_pure_python_socks5_handshake(self):
        received = {}
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        def mock_socks5():
            cs, _ = srv.accept()
            try:
                received["greet"] = cs.recv(3)
                cs.sendall(b"\x05\x00")
                hdr = cs.recv(4)
                alen = cs.recv(1)[0]
                host = cs.recv(alen)
                dport = struct.unpack("!H", cs.recv(2))[0]
                received["target"] = (host.decode(), dport, hdr[1], hdr[3])
                cs.sendall(b"\x05\x01\x00\x01\x00\x00\x00\x00\x00\x00")
            finally:
                cs.close(); srv.close()
        t = threading.Thread(target=mock_socks5, daemon=True); t.start()
        conn = yt_sub.Socks5HTTPSConnection("translate.googleapis.com", 443, "127.0.0.1", port, timeout=2)
        with self.assertRaises(RuntimeError): conn.connect()
        t.join(timeout=2)
        self.assertEqual(received["greet"], b"\x05\x01\x00")
        self.assertEqual(received["target"], ("translate.googleapis.com", 443, 1, 3))
    def test_parsers_and_streaming(self):
        j3 = json.dumps({"events": [
            {"tStartMs": 500, "dDurationMs": 1000, "segs": [{"utf8": "[Music]"}]},
            {"tStartMs": 1500, "dDurationMs": 2000, "segs": [{"utf8": "♪ Hello world."}]},
        ]})
        parsed = yt_sub.parse_any_subtitle(j3)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["en"], "Hello world.")
if __name__ == "__main__":
    res = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(TestPythonV61))
    sys.exit(0 if res.wasSuccessful() else 1)
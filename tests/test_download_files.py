"""Exercise real curl resume against a small, deliberately interrupted transfer."""

from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest

from astropy.io import fits

spec = importlib.util.spec_from_file_location(
    "download_files", Path(__file__).parents[1] / "scripts/download_files.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class DownloadTests(unittest.TestCase):
    def test_local_inventory_and_conflicting_id(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "object.fits"
            fits.PrimaryHDU().writeto(path)
            entry = dict(id="first", path=path.name, size_bytes=path.stat().st_size)
            manifest = root / "inventory.json"
            manifest.write_text(json.dumps({"files": [entry]}))
            with redirect_stdout(StringIO()):
                module.download(manifest, root)
                manifest.write_text(json.dumps({"files": [dict(entry, id="second")]}))
                with self.assertRaisesRegex(ValueError, "Recorded dataset ID conflicts"):
                    module.download(manifest, root)

    def test_interruption_resume_existing_and_corruption(self):
        stream = BytesIO()
        fits.PrimaryHDU().writeto(stream)
        payload = stream.getvalue()
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                requested_range = self.headers.get("Range")
                requests.append(requested_range)
                start = int(requested_range.removeprefix("bytes=").removesuffix("-")) if requested_range else 0
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(payload) - start))
                if start:
                    self.send_header("Content-Range", f"bytes {start}-{len(payload)-1}/{len(payload)}")
                self.end_headers()
                self.wfile.write(payload[:1000] if len(requests) == 1 else payload[start:])
                self.close_connection = True

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            entry = {"id": "example", "category": "OBJECT", "path": "raw/example.fits",
                     "size_bytes": len(payload), "url": f"http://127.0.0.1:{server.server_port}/file"}
            manifest = root / "inventory.json"
            manifest.write_text(json.dumps({"files": [entry]}))
            try:
                with redirect_stdout(StringIO()):
                    module.download(manifest, root)
                    self.assertEqual(requests, [None, "bytes=1000-"])
                    self.assertEqual((root / entry["path"]).read_bytes(), payload)
                    module.download(manifest, root)
                    self.assertEqual(len(requests), 2)
                    with (root / entry["path"]).open("r+b") as file:
                        file.seek(-1, 2)
                        file.write(b"x")
                    with self.assertRaisesRegex(ValueError, "checksum changed"):
                        module.download(manifest, root)
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_truncated_fits_and_escaping_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stream = BytesIO()
            fits.PrimaryHDU(data=[1, 2, 3]).writeto(stream)
            broken = stream.getvalue()[:2880]
            path = root / "truncated.fits"
            path.write_bytes(broken)
            with self.assertRaisesRegex(ValueError, "Truncated FITS"):
                module.verify(path, len(broken))
            manifest = root / "inventory.json"
            manifest.write_text(json.dumps({"files": [{"path": "../escape.fits", "size_bytes": 1}]}))
            with self.assertRaisesRegex(ValueError, "outside dataset"):
                module.download(manifest, root)


if __name__ == "__main__":
    unittest.main()

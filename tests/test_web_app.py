import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer

from PyPDF2 import PdfReader
import web_app


class WebIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        web_app.DATA_ROOT = cls.root
        web_app.JOB = web_app.Job()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web_app.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

        station = cls.root / "station.txt"
        header = ["header"] * 16
        header[6] = "date\t01/01/2026"
        samples = [f"00:00:{i:02d}.000\t{70 if 3 <= i <= 8 else 50}" for i in range(15)]
        station.write_text("\n".join(header + samples), encoding="latin1")
        arpa = cls.root / "arpa.txt"
        samples = [f"01/01/2026 00:00:{i:02d};{69 if 3 <= i <= 8 else 49}" for i in range(15)]
        arpa.write_text("\n".join(["header"] * 6 + ["time;LAeq"] + samples))
        cls.csv = cls.root / "VBS-test.csv"
        cls.csv.write_text(
            "Nome;id;file_staz;file_ARPA;thr;dur;lag\n"
            f"Test;100;{station};{arpa};60;3;0\n"
        )

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def submit(self, data):
        return self.post("/api/run", data)

    def post(self, path, data):
        return self.request("POST", path, json.dumps(data), {
            "Content-Type": "application/json", "X-Requested-With": "verifica-eventi"
        })

    def preview(self, path):
        status, data = self.request("GET", "/api/input?path=" + path)
        self.assertEqual(status, 200)
        return data

    def wait_for_job(self):
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            _, status = self.request("GET", "/api/status")
            if status["status"] != "running":
                return status
            time.sleep(0.2)
        self.fail("Elaborazione non terminata entro 120 secondi.")

    def test_browse_and_invalid_requests(self):
        status, data = self.request("GET", "/api/browse?path=/")
        self.assertEqual(status, 200)
        self.assertIn("VBS-test.csv", [item["name"] for item in data["entries"]])
        self.assertEqual(data["path"], "/data")
        (self.root / "data").mkdir(exist_ok=True)
        status, data = self.request("GET", "/api/browse?path=/data/data")
        self.assertEqual((status, data["path"]), (200, "/data/data"))
        self.assertEqual(self.request("GET", "/api/browse?path=/../")[0], 400)
        self.assertEqual(self.submit({"input": "/VBS-test.csv", "output": "/../outside", "start_page": 10})[0], 400)
        self.assertEqual(self.submit({"input": "/VBS-test.csv", "output": "/out", "start_page": 0})[0], 400)
        self.assertEqual(self.request("POST", "/api/run", "{}")[0], 400)

    def test_validate_edit_save_and_concurrent_change(self):
        path = self.root / "VBS-edit.csv"
        path.write_text(
            "\ufeffNome;id;file_staz;file_ARPA;thr;dur;lag;Note\r\n"
            f'"Prima; stazione";101;{self.root / "station.txt"};{self.root / "arpa.txt"};60;3;0;"nota; originale"\r\n',
            encoding="utf-8", newline="",
        )
        data = self.preview("/data/VBS-edit.csv")
        self.assertEqual(data["errors"], [])
        self.assertEqual(data["rows"][0][-1], "nota; originale")
        initial = path.read_bytes()
        data["rows"][0][4] = "non valido"
        status, error = self.post("/api/input", {"input": "/data/VBS-edit.csv", "version": data["version"], "rows": data["rows"]})
        self.assertEqual(status, 400)
        self.assertIn("thr", error["error"])
        self.assertEqual(path.read_bytes(), initial)
        data["rows"][0][0] = "Modificata"
        data["rows"][0][4] = "65"
        data["rows"][0][-1] = "nuova; nota"
        status, saved = self.post("/api/input", {"input": "/data/VBS-edit.csv", "version": data["version"], "rows": data["rows"]})
        self.assertEqual(status, 200)
        self.assertEqual(saved["rows"], data["rows"])
        self.assertTrue(path.read_bytes().startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"\r\n", path.read_bytes())
        self.assertNotEqual(saved["version"], data["version"])
        status, error = self.post("/api/input", {"input": "/data/VBS-edit.csv", "version": data["version"], "rows": data["rows"]})
        self.assertEqual(status, 400)
        self.assertIn("cambiato", error["error"])
        status, error = self.submit({"input": "/data/VBS-edit.csv", "output": "/out", "start_page": 10, "version": data["version"]})
        self.assertEqual(status, 400)
        self.assertIn("cambiato", error["error"])

    def test_invalid_input_is_shown_and_blocks_run(self):
        path = self.root / "VBS-invalid.csv"
        path.write_text("Nome;id;file_staz;file_ARPA;thr;dur;lag\nTest;1;missing;missing;abc;0;\n")
        data = self.preview("/data/VBS-invalid.csv")
        self.assertTrue(any("file_staz" in error for error in data["errors"]))
        self.assertTrue(any("thr" in error for error in data["errors"]))
        self.assertTrue(any("dur" in error for error in data["errors"]))
        self.assertTrue(any("lag" in error for error in data["errors"]))
        status, result = self.submit({"input": "/data/VBS-invalid.csv", "output": "/out", "start_page": 10, "version": data["version"]})
        self.assertEqual(status, 400)
        self.assertIn("non è valido", result["error"])

    @unittest.skipUnless(os.environ.get("PLOTLY_IMAGE_ENGINE") == "kaleido",
                         "Il test completo richiede il container con Kaleido.")
    def test_full_workflow_and_repeat(self):
        output = self.root / "output"
        output.mkdir(exist_ok=True)
        (output / "999_old.html.png").write_bytes(b"old")
        version = self.preview("/data/VBS-test.csv")["version"]
        for page in (10, 15):
            request = {"input": "/data/VBS-test.csv", "output": "/data/output", "start_page": page, "version": version}
            status, _ = self.submit(request)
            self.assertEqual(status, 202)
            self.assertEqual(self.submit(request)[0], 400)
            result = self.wait_for_job()
            self.assertEqual(result["status"], "success", result["log"])
            self.assertIn(str(page), PdfReader(output / "Allegato_completo.pdf").pages[0].extract_text())
            self.assertTrue((output / "100_output_events.html").is_file())
            self.assertTrue((output / "100_output_events.html.png").is_file())
            self.assertTrue((output / "100_output_events.pdf").is_file())
        self.assertFalse(list(output.glob(".verifica-eventi-*")))

    def test_failure_is_visible(self):
        broken_arpa = self.root / "broken.txt"
        broken_arpa.write_text("dati incompleti\n")
        bad = self.root / "VBS-bad.csv"
        bad.write_text("Nome;id;file_staz;file_ARPA;thr;dur;lag\n"
                       f"Test;100;{self.root / 'station.txt'};{broken_arpa};60;3;0\n")
        version = self.preview("/data/VBS-bad.csv")["version"]
        status, _ = self.submit({"input": "/VBS-bad.csv", "output": "/failed", "start_page": 10, "version": version})
        self.assertEqual(status, 202)
        result = self.wait_for_job()
        self.assertEqual(result["status"], "failed")
        self.assertIn("Nessuna stazione elaborata", result["log"])


if __name__ == "__main__":
    unittest.main()

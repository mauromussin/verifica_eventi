import csv
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path, PureWindowsPath
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import quote

from PyPDF2 import PdfReader
import web_app


ARPA_PROFILE = {
    "delimiter": ";",
    "skiprows": 7,
    "has_header": False,
    "timestamp_column": 0,
    "date_column": None,
    "time_column": None,
    "value_column": 1,
    "decimal": ",",
    "timestamp_format": "%d/%m/%Y %H:%M:%S",
}


class WebIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.host_root = PureWindowsPath(r"E:\Checklist")
        cls.environment = patch.dict(os.environ, {"DATA_ROOT": str(cls.root), "HOST_DATA_DIR": str(cls.host_root)})
        cls.environment.start()
        cls.original_root, cls.original_host, cls.original_job = web_app.DATA_ROOT, web_app.HOST_DATA_DIR, web_app.JOB
        web_app.DATA_ROOT = cls.root
        web_app.HOST_DATA_DIR = cls.host_root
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
        with cls.csv.open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(["Nome", "id", "file_staz", "file_ARPA", "thr", "dur", "lag", "file_ARPA_format"])
            writer.writerow([
                "Test", "100", "/data/station.txt", "arpa.txt", "60", "3", "0",
                json.dumps(ARPA_PROFILE, separators=(",", ":")),
            ])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        web_app.DATA_ROOT, web_app.HOST_DATA_DIR, web_app.JOB = cls.original_root, cls.original_host, cls.original_job
        cls.environment.stop()
        cls.temp.cleanup()

    def raw_request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def request(self, method, path, body=None, headers=None):
        status, _, body = self.raw_request(method, path, body, headers)
        return status, json.loads(body)

    def submit(self, data):
        return self.post("/api/run", data)

    def post(self, path, data):
        return self.request("POST", path, json.dumps(data), {
            "Content-Type": "application/json", "X-Requested-With": "verifica-eventi"
        })

    def preview(self, path):
        status, data = self.request("GET", "/api/input?path=" + quote(path, safe=""))
        self.assertEqual(status, 200)
        return data

    def approve_format(self, path, version, profile=ARPA_PROFILE, row_index=0):
        status, data = self.post("/api/arpa/approve", {
            "input": path, "version": version, "row_index": row_index, "profile": profile
        })
        self.assertEqual(status, 200, data)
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
        self.assertEqual(data["path"], str(self.host_root))
        self.assertIsNone(data["parent"])
        (self.root / "data").mkdir(exist_ok=True)
        status, data = self.request("GET", "/api/browse?path=/data/data")
        self.assertEqual((status, data["path"]), (200, str(self.host_root / "data")))
        self.assertEqual(data["parent"], str(self.host_root))
        self.assertEqual(self.request("GET", "/api/browse?path=/../")[0], 400)
        self.assertEqual(self.submit({"input": "/VBS-test.csv", "output": "/../outside", "start_page": 10})[0], 400)
        self.assertEqual(self.submit({"input": "/VBS-test.csv", "output": "/out", "start_page": 0})[0], 400)
        self.assertEqual(self.request("POST", "/api/run", "{}")[0], 400)

    def test_validate_edit_save_and_concurrent_change(self):
        path = self.root / "VBS-edit.csv"
        path.write_text(
            "\ufeffNome;id;file_staz;file_ARPA;thr;dur;lag;Note\r\n"
            '"Prima; stazione";101;/data/station.txt;arpa.txt;60;3;0;"nota; originale"\r\n',
            encoding="utf-8", newline="",
        )
        data = self.preview("/data/VBS-edit.csv")
        self.assertEqual(data["errors"], [])
        self.assertEqual(data["rows"][0][-1], "nota; originale")
        self.assertEqual(data["rows"][0][2:4], [str(self.host_root / "station.txt"), str(self.host_root / "arpa.txt")])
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
        self.assertIn(b"/data/station.txt;arpa.txt", path.read_bytes())
        self.assertNotEqual(saved["version"], data["version"])
        (self.root / "nuovo arpa.txt").write_text("misura\n")
        saved["rows"][0][3] = str(self.host_root / "nuovo arpa.txt")
        status, _ = self.post("/api/input", {"input": "/data/VBS-edit.csv", "version": saved["version"], "rows": saved["rows"]})
        self.assertEqual(status, 200)
        self.assertIn(str(self.host_root / "nuovo arpa.txt"), path.read_text(encoding="utf-8-sig"))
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

    def test_arpa_preview_manual_mapping_and_saved_approval(self):
        arpa = self.root / "custom.csv"
        arpa.write_text(
            "exported metadata\nDate,Clock,Level\n04.14.2026,12:11:06,56.2\n04.14.2026,12:11:07,57.0\n"
        )
        config = self.root / "VBS-custom.csv"
        config.write_text(
            "Nome;id;file_staz;file_ARPA;thr;dur;lag\n"
            "Custom;100;/data/station.txt;/data/custom.csv;60;3;0\n"
        )
        input_path = str(self.host_root / config.name)
        version = self.preview(input_path)["version"]

        status, detected = self.post("/api/arpa/preview", {"path": "/data/custom.csv"})
        self.assertEqual(status, 200)
        self.assertFalse(detected["recognized"])
        self.assertIn("Date,Clock,Level", detected["raw_preview"])

        profile = {
            "delimiter": ",",
            "skiprows": 1,
            "has_header": True,
            "timestamp_column": None,
            "date_column": 0,
            "time_column": 1,
            "value_column": 2,
            "decimal": ".",
            "timestamp_format": "%m.%d.%Y %H:%M:%S",
        }
        status, preview = self.post("/api/arpa/preview", {
            "path": "/data/custom.csv", "profile": profile
        })
        self.assertEqual(status, 200)
        self.assertTrue(preview["recognized"], preview["message"])
        self.assertEqual(preview["sample"][0], {"Time": "14/04/2026 12:11:06", "LAeq": 56.2})

        saved = self.approve_format(input_path, version, profile)
        self.assertEqual(saved["arpa_formats_pending"], [])
        self.assertIn("file_ARPA_format", saved["headers"])
        self.assertEqual(json.loads(saved["rows"][0][-1]), profile)

    def test_run_requires_approved_arpa_format(self):
        config = self.root / "VBS-unapproved.csv"
        config.write_text(
            "Nome;id;file_staz;file_ARPA;thr;dur;lag\n"
            "Test;101;/data/station.txt;arpa.txt;60;3;0\n"
        )
        input_path = str(self.host_root / config.name)
        data = self.preview(input_path)
        self.assertEqual(data["arpa_formats_pending"], [0])
        status, result = self.submit({
            "input": input_path, "output": "/out", "start_page": 10, "version": data["version"]
        })
        self.assertEqual(status, 400)
        self.assertIn("Approva il formato ARPA", result["error"])

    def test_full_workflow_and_repeat(self):
        output = self.root / "output"
        output.mkdir(exist_ok=True)
        (output / "999_old.html.png").write_bytes(b"old")
        (output / "999_output_events.html").write_text("vecchio grafico")
        input_path = str(self.host_root / "VBS-test.csv")
        version = self.preview(input_path)["version"]
        previous_url = None
        for page in (10, 15):
            request = {"input": input_path, "output": str(self.host_root / "output"), "start_page": page, "version": version}
            status, _ = self.submit(request)
            self.assertEqual(status, 202)
            if previous_url:
                self.assertEqual(self.request("GET", "/" + previous_url)[0], 404)
            self.assertEqual(self.submit(request)[0], 400)
            result = self.wait_for_job()
            self.assertEqual(result["status"], "success", result["log"])
            self.assertEqual([graph["name"] for graph in result["graphs"]], ["100_output_events.html"])
            previous_url = result["graphs"][0]["url"]
            status, headers, body = self.raw_request("GET", "/" + previous_url)
            self.assertEqual(status, 200)
            self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
            self.assertIn("sandbox allow-scripts", headers["Content-Security-Policy"])
            self.assertIn(b"Plotly.newPlot", body)
            self.assertIn(str(page), PdfReader(output / "Allegato_completo.pdf").pages[0].extract_text())
            self.assertTrue((output / "100_output_events.html").is_file())
            self.assertTrue((output / "100_output_events.html.png").is_file())
            self.assertEqual((output / "100_output_events.html.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
            self.assertTrue((output / "100_output_events.pdf").is_file())
        self.assertFalse(list(output.glob(".verifica-eventi-*")))
        self.assertEqual(self.request("GET", "/api/graphs/invalid/0")[0], 404)
        self.assertEqual(self.request("GET", "/api/graphs/invalid/../VBS-test.csv")[0], 404)
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / "outside.html"
            target.write_text("esterno")
            graph = output / "100_output_events.html"
            backup = output / "graph-backup"
            graph.rename(backup)
            try:
                try:
                    graph.symlink_to(target)
                except OSError:
                    self.skipTest("Il sistema non consente la creazione di collegamenti simbolici.")
                self.assertEqual(self.request("GET", "/" + previous_url)[0], 404)
            finally:
                graph.unlink(missing_ok=True)
                backup.rename(graph)

    def test_failure_is_visible(self):
        broken_arpa = self.root / "broken.txt"
        broken_arpa.write_text("dati incompleti\n")
        bad = self.root / "VBS-bad.csv"
        with bad.open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(["Nome", "id", "file_staz", "file_ARPA", "thr", "dur", "lag", "file_ARPA_format"])
            writer.writerow([
                "Test", "100", "/data/station.txt", "/data/broken.txt", "60", "3", "0",
                json.dumps(ARPA_PROFILE, separators=(",", ":")),
            ])
        version = self.preview("/data/VBS-bad.csv")["version"]
        status, _ = self.submit({"input": "/VBS-bad.csv", "output": "/failed", "start_page": 10, "version": version})
        self.assertEqual(status, 202)
        result = self.wait_for_job()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["graphs"], [])
        self.assertIn("Nessuna stazione elaborata", result["log"])

    def test_measurement_paths_must_stay_inside_host_root(self):
        path = self.root / "VBS-paths.csv"
        path.write_text(
            "Nome;id;file_staz;file_ARPA;thr;dur;lag\n"
            "Test;100;E:\\Checklist-other\\station.txt;../arpa.txt;60;3;0\n"
        )
        data = self.preview(str(self.host_root / path.name))
        self.assertTrue(any("file_staz" in error and str(self.host_root) in error for error in data["errors"]))
        self.assertTrue(any("file_ARPA" in error and str(self.host_root) in error for error in data["errors"]))
        self.assertEqual(self.submit({"input": str(self.host_root / path.name), "output": str(self.host_root / "out"),
                                      "start_page": 10, "version": data["version"]})[0], 400)
        with tempfile.TemporaryDirectory() as outside:
            target = Path(outside) / "outside.txt"
            target.write_text("misura\n")
            link = self.root / "outside-link.txt"
            try:
                link.symlink_to(target)
            except OSError:
                self.skipTest("Il sistema non consente la creazione di collegamenti simbolici.")
            path.write_text(
                "Nome;id;file_staz;file_ARPA;thr;dur;lag\n"
                "Test;100;outside-link.txt;/data/../outside.txt;60;3;0\n"
            )
            data = self.preview(str(self.host_root / path.name))
            self.assertTrue(any("file_staz" in error for error in data["errors"]))
            self.assertTrue(any("file_ARPA" in error for error in data["errors"]))

    def test_windows_paths_are_translated_for_validation_and_processing(self):
        path = self.root / "VBS-windows.csv"
        path.write_text(
            "Nome;id;file_staz;file_ARPA;thr;dur;lag\n"
            f"Test;100;{self.host_root / 'station.txt'};{self.host_root / 'arpa.txt'};60;3;0\n"
        )
        data = self.preview(str(self.host_root / path.name))
        self.assertEqual(data["errors"], [])
        approved = self.approve_format(str(self.host_root / path.name), data["version"])
        status, _ = self.submit({"input": str(self.host_root / path.name), "output": str(self.host_root / "windows-out"),
                                 "start_page": 10, "version": approved["version"]})
        self.assertEqual(status, 202)
        result = self.wait_for_job()
        self.assertEqual(result["status"], "success", result["log"])
        self.assertIn(str(self.host_root), result["log"])
        self.assertNotIn(str(self.root), result["log"])
        self.assertTrue((self.root / "windows-out" / "Allegato_completo.pdf").is_file())


if __name__ == "__main__":
    unittest.main()

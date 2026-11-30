import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


DATA_ROOT = Path(os.environ.get("DATA_ROOT", "/data")).resolve()
INDEX = Path(__file__).parent / "web" / "index.html"
MAX_LOG = 100_000
MAX_CSV_BYTES = 2_000_000
REQUIRED_COLUMNS = ("Nome", "id", "file_staz", "file_ARPA", "thr", "dur", "lag")


def data_path(value):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Percorso non valido.")
    if value == "/data":
        value = "/"
    elif value.startswith("/data/"):
        value = value[5:]
    path = (DATA_ROOT / value.lstrip("/")).resolve()
    if not path.is_relative_to(DATA_ROOT):
        raise ValueError("Il percorso deve essere all'interno di /data.")
    return path


def display_path(path):
    return "/data" if path == DATA_ROOT else "/data/" + path.relative_to(DATA_ROOT).as_posix()


def read_input(path):
    if not path.is_file() or path.suffix.lower() != ".csv":
        raise ValueError("Selezionare un file CSV esistente.")
    with path.open("rb") as file:
        content = file.read(MAX_CSV_BYTES + 1)
    if len(content) > MAX_CSV_BYTES:
        raise ValueError("Il CSV supera la dimensione massima di 2 MB.")
    try:
        text = content.decode("utf-8-sig")
        records = [row for row in csv.reader(io.StringIO(text, newline=""), delimiter=";", strict=True) if row]
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError(f"CSV non leggibile come UTF-8: {exc}") from exc
    if not records:
        raise ValueError("Il CSV è vuoto.")
    headers, rows = records[0], records[1:]
    if len(headers) != len(set(headers)):
        raise ValueError("Il CSV contiene intestazioni duplicate.")
    if any(len(row) != len(headers) for row in rows):
        raise ValueError("Il numero di colonne non è uguale in tutte le righe del CSV.")
    return content, headers, rows


def validate_input(path, headers, rows):
    errors = []
    missing = [name for name in REQUIRED_COLUMNS if name not in headers]
    if missing:
        errors.append("Colonne mancanti: " + ", ".join(missing))
        return errors
    if not rows:
        errors.append("Il CSV non contiene stazioni.")
    from verifica_eventi_lib.report_merge import get_custom_order_for_airport
    try:
        get_custom_order_for_airport(str(path))
    except ValueError as exc:
        errors.append(str(exc))
    seen_ids = set()
    for number, row in enumerate(rows, start=2):
        values = dict(zip(headers, row))
        for field in REQUIRED_COLUMNS:
            if not values[field].strip():
                errors.append(f"Riga {number}: {field} è obbligatorio.")
        if values["id"].strip():
            try:
                station_id = int(values["id"])
                if station_id < 0:
                    raise ValueError()
                if station_id in seen_ids:
                    errors.append(f"Riga {number}: id {station_id} duplicato.")
                seen_ids.add(station_id)
            except ValueError:
                errors.append(f"Riga {number}: id deve essere un intero non negativo.")
        for field in ("file_staz", "file_ARPA"):
            if values[field].strip() and not Path(values[field]).is_file():
                errors.append(f"Riga {number}: {field} non è un file accessibile: {values[field]}")
        if values["thr"].strip():
            try:
                if not math.isfinite(float(values["thr"])):
                    raise ValueError()
            except ValueError:
                errors.append(f"Riga {number}: thr deve essere un numero finito con il punto decimale.")
        for field in ("dur", "lag"):
            if values[field].strip():
                try:
                    value = int(values[field])
                    if field == "dur" and value < 1:
                        raise ValueError()
                except ValueError:
                    errors.append(f"Riga {number}: {field} deve essere un intero" +
                                  (" positivo." if field == "dur" else "."))
    return errors


def input_preview(path):
    content, headers, rows = read_input(path)
    return {"headers": headers, "rows": rows,
            "version": hashlib.sha256(content).hexdigest(),
            "errors": validate_input(path, headers, rows)}


def save_input(path, version, rows):
    with JOB.lock:
        if JOB.state["status"] == "running":
            raise ValueError("Non è possibile salvare durante un'elaborazione.")
        content, headers, original_rows = read_input(path)
        if version != hashlib.sha256(content).hexdigest():
            raise ValueError("Il CSV è cambiato: ricaricalo prima di salvare.")
        if (not isinstance(rows, list) or len(rows) != len(original_rows)
                or any(not isinstance(row, list) or len(row) != len(headers)
                       or any(not isinstance(cell, str) for cell in row) for row in rows)):
            raise ValueError("Struttura delle righe non valida.")
        errors = validate_input(path, headers, rows)
        if errors:
            raise ValueError("\n".join(errors))
        buffer = io.StringIO(newline="")
        writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n" if b"\r\n" in content else "\n")
        writer.writerow(headers)
        writer.writerows(rows)
        updated = buffer.getvalue().encode("utf-8-sig" if content.startswith(b"\xef\xbb\xbf") else "utf-8")
        if len(updated) > MAX_CSV_BYTES:
            raise ValueError("Il CSV modificato supera la dimensione massima di 2 MB.")
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".verifica-csv-", delete=False) as file:
                temp_path = Path(file.name)
                file.write(updated)
            os.chmod(temp_path, path.stat().st_mode)
            os.replace(temp_path, path)
        finally:
            if temp_path is not None and temp_path.exists():
                temp_path.unlink()
    return input_preview(path)


class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"status": "idle", "log": ""}

    def start(self, input_file, output_dir, start_page, version):
        with self.lock:
            if self.state["status"] == "running":
                raise ValueError("Un'elaborazione è già in corso.")
            preview = input_preview(input_file)
            if preview["version"] != version:
                raise ValueError("Il CSV è cambiato: ricaricalo e validalo prima di avviare.")
            if preview["errors"]:
                raise ValueError("Il CSV non è valido:\n" + "\n".join(preview["errors"]))
            self.state = {"status": "running", "log": ""}
            try:
                process = subprocess.Popen(
                    [sys.executable, "-u", __file__, "--run", str(input_file),
                     str(output_dir), str(start_page), version],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                )
            except OSError:
                self.state = {"status": "failed", "log": "Impossibile avviare l'elaborazione."}
                raise
            threading.Thread(target=self._collect, args=(process,), daemon=True).start()

    def _collect(self, process):
        assert process.stdout is not None
        with process.stdout:
            for line in process.stdout:
                with self.lock:
                    self.state["log"] = (self.state["log"] + line)[-MAX_LOG:]
        code = process.wait()
        with self.lock:
            self.state["status"] = "success" if code == 0 else "failed"

    def snapshot(self):
        with self.lock:
            return self.state.copy()


JOB = Job()


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/":
            body = INDEX.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/status":
            self.send_json(200, JOB.snapshot())
        elif url.path == "/api/input":
            try:
                path = data_path(parse_qs(url.query).get("path", [""])[0])
                self.send_json(200, input_preview(path))
            except (ValueError, OSError) as exc:
                self.send_json(400, {"error": str(exc)})
        elif url.path == "/api/browse":
            try:
                path = data_path(parse_qs(url.query).get("path", ["/"])[0])
                if not path.is_dir():
                    raise ValueError("La cartella non esiste.")
                entries = []
                for child in path.iterdir():
                    resolved = child.resolve()
                    if not resolved.is_relative_to(DATA_ROOT):
                        continue
                    if child.is_dir() or (child.is_file() and child.suffix.lower() == ".csv"):
                        entries.append({"name": child.name, "path": display_path(resolved),
                                        "directory": child.is_dir()})
                entries.sort(key=lambda item: (not item["directory"], item["name"].casefold()))
                self.send_json(200, {"path": display_path(path), "entries": entries})
            except (ValueError, OSError) as exc:
                self.send_json(400, {"error": str(exc)})
        else:
            self.send_json(404, {"error": "Risorsa non trovata."})

    def do_POST(self):
        if self.path not in ("/api/run", "/api/input"):
            self.send_json(404, {"error": "Risorsa non trovata."})
            return
        if self.headers.get("Content-Type") != "application/json" or self.headers.get("X-Requested-With") != "verifica-eventi":
            self.send_json(400, {"error": "Richiesta non valida."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 8_000_000:
                raise ValueError("Dimensione della richiesta non valida.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Dati non validi.")
            input_file = data_path(data.get("input"))
            if self.path == "/api/input":
                self.send_json(200, save_input(input_file, data.get("version"), data.get("rows")))
                return
            output_dir = data_path(data.get("output"))
            page = data.get("start_page")
            if not input_file.is_file() or input_file.suffix.lower() != ".csv":
                raise ValueError("Selezionare un file CSV esistente.")
            if output_dir.exists() and not output_dir.is_dir():
                raise ValueError("Il percorso di output non è una cartella.")
            if type(page) is not int or page < 1:
                raise ValueError("La pagina iniziale deve essere un numero intero positivo.")
            JOB.start(input_file, output_dir, page, data.get("version"))
            self.send_json(202, JOB.snapshot())
        except (ValueError, TypeError, json.JSONDecodeError, OSError) as exc:
            self.send_json(400, {"error": str(exc)})


def run(input_file, output_dir, start_page, version):
    from verifica_eventi_lib.eventi import process_and_merge_files
    from verifica_eventi_lib.report_merge import merge_all

    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".verifica-eventi-", dir=output_dir) as temporary:
        content, _, _ = read_input(input_file)
        if hashlib.sha256(content).hexdigest() != version:
            raise ValueError("Il CSV è cambiato dopo la validazione; ripetere l'operazione.")
        snapshot_dir = Path(temporary) / "input"
        snapshot_dir.mkdir()
        snapshot = snapshot_dir / input_file.name
        snapshot.write_bytes(content)
        print(f"Elaborazione di {input_file}...")
        if process_and_merge_files(str(snapshot), temporary) is None:
            raise RuntimeError("Nessuna stazione elaborata; controllare i messaggi precedenti.")
        merge_all(str(input_file), temporary, start_page)
        for file in Path(temporary).iterdir():
            if file.is_file():
                os.replace(file, output_dir / file.name)
    print(f"Elaborazione terminata. Risultati in {output_dir}")


if __name__ == "__main__":
    if len(sys.argv) == 6 and sys.argv[1] == "--run":
        run(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]), sys.argv[5])
    else:
        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        print("Interfaccia disponibile sulla porta 8000.")
        ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()

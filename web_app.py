import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import secrets
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


DATA_ROOT = Path(os.environ.get("DATA_ROOT", "/data")).resolve()
host_root = os.environ.get("HOST_DATA_DIR", str(DATA_ROOT))
HOST_DATA_DIR = PureWindowsPath(host_root) if PureWindowsPath(host_root).drive else PurePosixPath(host_root)
if not HOST_DATA_DIR.is_absolute():
    raise ValueError("HOST_DATA_DIR deve essere un percorso assoluto.")
INDEX = Path(__file__).parent / "web" / "index.html"
MAX_LOG = 100_000
MAX_CSV_BYTES = 2_000_000
REQUIRED_COLUMNS = ("Nome", "id", "file_staz", "file_ARPA", "thr", "dur", "lag")


def data_path(value, *, allow_virtual=False):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError("Percorso non valido.")
    windows_path = PureWindowsPath(value)
    if isinstance(HOST_DATA_DIR, PureWindowsPath) and windows_path.is_absolute():
        if not windows_path.is_relative_to(HOST_DATA_DIR):
            raise ValueError(f"Il percorso deve essere all'interno di {HOST_DATA_DIR}.")
        parts = windows_path.relative_to(HOST_DATA_DIR).parts
    elif windows_path.drive:
        raise ValueError(f"Il percorso deve essere all'interno di {HOST_DATA_DIR}.")
    else:
        normalized = value.replace("\\", "/")
        posix_path = PurePosixPath(normalized)
        if isinstance(HOST_DATA_DIR, PurePosixPath) and posix_path.is_absolute() and posix_path.is_relative_to(HOST_DATA_DIR):
            parts = posix_path.relative_to(HOST_DATA_DIR).parts
        elif normalized == "/data" or normalized.startswith("/data/"):
            parts = PurePosixPath(normalized[5:].lstrip("/")).parts
        elif posix_path.is_absolute():
            if not allow_virtual:
                raise ValueError(f"Il percorso deve essere all'interno di {HOST_DATA_DIR}.")
            parts = PurePosixPath(normalized.lstrip("/")).parts
        else:
            parts = posix_path.parts
    path = DATA_ROOT.joinpath(*parts).resolve()
    if not path.is_relative_to(DATA_ROOT):
        raise ValueError(f"Il percorso deve essere all'interno di {HOST_DATA_DIR}.")
    return path


def display_path(path):
    return str(HOST_DATA_DIR.joinpath(*path.relative_to(DATA_ROOT).parts))


def display_rows(headers, rows):
    indices = [headers.index(name) for name in ("file_staz", "file_ARPA") if name in headers]
    displayed = [row.copy() for row in rows]
    for row in displayed:
        for index in indices:
            if row[index].strip():
                try:
                    row[index] = display_path(data_path(row[index]))
                except ValueError:
                    # Keep invalid values visible; validation reports the error.
                    pass
    return displayed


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
        get_custom_order_for_airport(display_path(path))
    except ValueError as exc:
        errors.append(str(exc))
    seen_ids = set()
    for number, row in enumerate(rows, start=2):
        values = dict(zip(headers, row))
        for field in REQUIRED_COLUMNS:
            if not values[field].strip():
                errors.append(f"Riga {number}: {field} è obbligatorio.")
        if values.get("file_ARPA_format", "").strip():
            try:
                from verifica_eventi_lib.arpa_import import validate_arpa_profile
                validate_arpa_profile(json.loads(values["file_ARPA_format"]))
            except (json.JSONDecodeError, ValueError):
                errors.append(f"Riga {number}: file_ARPA_format non contiene una mappatura valida.")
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
            if values[field].strip():
                try:
                    file_path = data_path(values[field])
                    if not file_path.is_file():
                        errors.append(f"Riga {number}: {field} non è un file accessibile: {display_path(file_path)}")
                except ValueError as exc:
                    errors.append(f"Riga {number}: {field}: {exc}")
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
    format_index = headers.index("file_ARPA_format") if "file_ARPA_format" in headers else None
    pending_formats = [
        index for index, row in enumerate(rows)
        if format_index is None or not row[format_index].strip()
    ]
    return {"headers": headers, "rows": display_rows(headers, rows),
            "version": hashlib.sha256(content).hexdigest(),
            "errors": validate_input(path, headers, rows),
            "arpa_formats_pending": pending_formats}


def write_input(path, original_content, headers, rows):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer, delimiter=";", lineterminator="\r\n" if b"\r\n" in original_content else "\n")
    writer.writerow(headers)
    writer.writerows(rows)
    updated = buffer.getvalue().encode("utf-8-sig" if original_content.startswith(b"\xef\xbb\xbf") else "utf-8")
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
        displayed_originals = display_rows(headers, original_rows)
        path_indices = [headers.index(name) for name in ("file_staz", "file_ARPA") if name in headers]
        saved_rows = [row.copy() for row in rows]
        for row, original, displayed in zip(saved_rows, original_rows, displayed_originals):
            for index in path_indices:
                if row[index] == displayed[index]:
                    row[index] = original[index]
        write_input(path, content, headers, saved_rows)
    return input_preview(path)


def save_arpa_format(path, version, row_index, profile):
    from verifica_eventi_lib.arpa_import import parse_arpa_file, validate_arpa_profile

    profile = validate_arpa_profile(profile)
    with JOB.lock:
        if JOB.state["status"] == "running":
            raise ValueError("Non è possibile approvare un formato durante un'elaborazione.")
        content, headers, rows = read_input(path)
        if version != hashlib.sha256(content).hexdigest():
            raise ValueError("Il CSV è cambiato: ricaricalo prima di approvare il formato.")
        if type(row_index) is not int or row_index < 0 or row_index >= len(rows):
            raise ValueError("Riga di configurazione non valida.")
        row_values = dict(zip(headers, rows[row_index]))
        if not row_values.get("file_ARPA", "").strip():
            raise ValueError("La riga selezionata non contiene un file_ARPA.")
        arpa_path = data_path(row_values["file_ARPA"])
        if not arpa_path.is_file():
            raise ValueError("Il file_ARPA selezionato non è accessibile.")
        parse_arpa_file(arpa_path, profile)

        if "file_ARPA_format" not in headers:
            headers.append("file_ARPA_format")
            rows = [row + [""] for row in rows]
        rows[row_index][headers.index("file_ARPA_format")] = json.dumps(
            profile, ensure_ascii=False, separators=(",", ":")
        )
        write_input(path, content, headers, rows)
    return input_preview(path)


class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"status": "idle", "log": "", "graphs": []}
        self.graph_files = []
        self.graph_job_id = None

    def start(self, input_file, output_dir, start_page, version):
        with self.lock:
            if self.state["status"] == "running":
                raise ValueError("Un'elaborazione è già in corso.")
            preview = input_preview(input_file)
            if preview["version"] != version:
                raise ValueError("Il CSV è cambiato: ricaricalo e validalo prima di avviare.")
            if preview["errors"]:
                raise ValueError("Il CSV non è valido:\n" + "\n".join(preview["errors"]))
            if preview["arpa_formats_pending"]:
                rows = ", ".join(str(index + 2) for index in preview["arpa_formats_pending"])
                raise ValueError(f"Approva il formato ARPA per le righe {rows} prima di avviare.")
            self.state = {"status": "running", "log": "", "graphs": []}
            self.graph_files = []
            self.graph_job_id = None
            temporary = None
            try:
                temporary = tempfile.TemporaryDirectory(prefix="verifica-job-")
                manifest = Path(temporary.name) / "graphs.json"
                job_id = secrets.token_urlsafe(16)
                process = subprocess.Popen(
                    [sys.executable, "-u", __file__, "--run", str(input_file),
                     str(output_dir), str(start_page), version, str(manifest)],
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                )
            except OSError:
                if temporary is not None:
                    temporary.cleanup()
                self.state = {"status": "failed", "log": "Impossibile avviare l'elaborazione.", "graphs": []}
                raise
            threading.Thread(target=self._collect, args=(process, temporary, manifest, output_dir, job_id), daemon=True).start()

    def _collect(self, process, temporary, manifest, output_dir, job_id):
        with temporary:
            assert process.stdout is not None
            with process.stdout:
                for line in process.stdout:
                    with self.lock:
                        line = line.replace(str(DATA_ROOT), str(HOST_DATA_DIR))
                        self.state["log"] = (self.state["log"] + line)[-MAX_LOG:]
            code = process.wait()
            try:
                names = json.loads(manifest.read_text(encoding="utf-8")) if code == 0 else []
                if not isinstance(names, list) or not all(
                    isinstance(name, str) and re.fullmatch(r"[0-9]+_output_events\.html", name)
                    for name in names
                ):
                    raise ValueError("Elenco dei grafici non valido.")
            except (OSError, ValueError) as exc:
                with self.lock:
                    self.state["log"] = (self.state["log"] + f"\nImpossibile elencare i grafici: {exc}\n")[-MAX_LOG:]
                    self.state["status"] = "failed"
                return
            with self.lock:
                self.graph_files = [output_dir / name for name in names]
                self.graph_job_id = job_id if code == 0 else None
                self.state["graphs"] = [
                    {"name": name, "url": f"api/graphs/{job_id}/{index}"}
                    for index, name in enumerate(names)
                ]
                self.state["status"] = "success" if code == 0 else "failed"

    def snapshot(self):
        with self.lock:
            return self.state.copy()

    def graph_file(self, job_id, index):
        with self.lock:
            if self.state["status"] != "success" or job_id != self.graph_job_id or index >= len(self.graph_files):
                return None
            return self.graph_files[index]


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
            self.send_json(200, {**JOB.snapshot(), "data_root": str(HOST_DATA_DIR)})
        elif re.fullmatch(r"/api/graphs/[A-Za-z0-9_-]+/[0-9]{1,10}", url.path):
            _, _, _, job_id, index = url.path.split("/")
            graph = JOB.graph_file(job_id, int(index))
            try:
                if graph is None:
                    raise FileNotFoundError()
                resolved = graph.resolve(strict=True)
                if not resolved.is_relative_to(DATA_ROOT) or resolved.parent != graph.parent:
                    raise FileNotFoundError()
                body = resolved.read_bytes()
            except FileNotFoundError:
                self.send_json(404, {"error": "Grafico non disponibile."})
                return
            except OSError:
                self.send_json(500, {"error": "Impossibile leggere il grafico."})
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "sandbox allow-scripts allow-popups allow-downloads; default-src 'none'; "
                             "script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:")
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/input":
            try:
                path = data_path(parse_qs(url.query).get("path", [""])[0], allow_virtual=True)
                self.send_json(200, input_preview(path))
            except (ValueError, OSError) as exc:
                self.send_json(400, {"error": str(exc)})
        elif url.path == "/api/browse":
            try:
                path = data_path(parse_qs(url.query).get("path", [""])[0], allow_virtual=True)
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
                parent = display_path(path.parent) if path != DATA_ROOT else None
                self.send_json(200, {"path": display_path(path), "parent": parent, "entries": entries})
            except (ValueError, OSError) as exc:
                self.send_json(400, {"error": str(exc)})
        else:
            self.send_json(404, {"error": "Risorsa non trovata."})

    def do_POST(self):
        if self.path not in ("/api/run", "/api/input", "/api/arpa/preview", "/api/arpa/approve"):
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
            if self.path == "/api/arpa/preview":
                arpa_path = data_path(data.get("path"))
                if not arpa_path.is_file():
                    raise ValueError("Il file_ARPA selezionato non è accessibile.")
                from verifica_eventi_lib.arpa_import import preview_arpa_file
                self.send_json(200, preview_arpa_file(arpa_path, data.get("profile")))
                return
            if self.path == "/api/arpa/approve":
                input_file = data_path(data.get("input"), allow_virtual=True)
                self.send_json(200, save_arpa_format(
                    input_file, data.get("version"), data.get("row_index"), data.get("profile")
                ))
                return
            input_file = data_path(data.get("input"), allow_virtual=True)
            if self.path == "/api/input":
                self.send_json(200, save_input(input_file, data.get("version"), data.get("rows")))
                return
            output_dir = data_path(data.get("output"), allow_virtual=True)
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
        content, headers, rows = read_input(input_file)
        if hashlib.sha256(content).hexdigest() != version:
            raise ValueError("Il CSV è cambiato dopo la validazione; ripetere l'operazione.")
        snapshot_dir = Path(temporary) / "input"
        snapshot_dir.mkdir()
        snapshot = snapshot_dir / input_file.name
        path_indices = [headers.index(name) for name in ("file_staz", "file_ARPA")]
        for row in rows:
            for index in path_indices:
                row[index] = str(data_path(row[index]))
        with snapshot.open("w", encoding="utf-8", newline="") as file:
            writer = csv.writer(file, delimiter=";")
            writer.writerow(headers)
            writer.writerows(rows)
        print(f"Elaborazione di {input_file}...")
        if process_and_merge_files(str(snapshot), temporary) is None:
            raise RuntimeError("Nessuna stazione elaborata; controllare i messaggi precedenti.")
        merge_all(display_path(input_file), temporary, start_page)
        graphs = []
        for file in Path(temporary).iterdir():
            if file.is_file():
                if re.fullmatch(r"[0-9]+_output_events\.html", file.name):
                    graphs.append(file.name)
                os.replace(file, output_dir / file.name)
    print(f"Elaborazione terminata. Risultati in {output_dir}")
    return sorted(graphs)


if __name__ == "__main__":
    if len(sys.argv) == 7 and sys.argv[1] == "--run":
        graphs = run(Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4]), sys.argv[5])
        Path(sys.argv[6]).write_text(json.dumps(graphs), encoding="utf-8")
    else:
        DATA_ROOT.mkdir(parents=True, exist_ok=True)
        print("Interfaccia disponibile sulla porta 8000.")
        ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()

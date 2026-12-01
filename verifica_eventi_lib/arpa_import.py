import csv
from datetime import datetime
from pathlib import Path

import pandas as pd


DELIMITERS = (";", ",", "\t", "|")
TIMESTAMP_FORMATS = (
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%d-%m-%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
)
DATE_FORMATS = ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y")
TIME_FORMATS = ("%H:%M:%S", "%H:%M:%S.%f", "%H:%M")
DEFAULT_PROFILE = {
    "delimiter": ";",
    "skiprows": 0,
    "has_header": False,
    "timestamp_column": 0,
    "date_column": None,
    "time_column": None,
    "value_column": 1,
    "decimal": "auto",
    "timestamp_format": "auto",
}


def _number(value):
    try:
        float(value.strip().replace(",", "."))
        return True
    except (AttributeError, ValueError):
        return False


def _matched_format(value, formats):
    for date_format in formats:
        try:
            datetime.strptime(value.strip(), date_format)
            return date_format
        except ValueError:
            continue
    return None


def validate_arpa_profile(profile):
    if not isinstance(profile, dict):
        raise ValueError("La mappatura ARPA deve essere un oggetto.")
    delimiter = profile.get("delimiter")
    if delimiter not in DELIMITERS:
        raise ValueError("Selezionare un separatore tra punto e virgola, virgola, tabulazione o pipe.")
    skiprows = profile.get("skiprows")
    if type(skiprows) is not int or not 0 <= skiprows <= 100000:
        raise ValueError("Il numero di righe iniziali da ignorare deve essere tra 0 e 100000.")
    has_header = profile.get("has_header")
    if type(has_header) is not bool:
        raise ValueError("Specificare se il file contiene una riga di intestazione.")

    def column_index(name):
        value = profile.get(name)
        if value is None:
            return None
        if type(value) is not int or value < 0:
            raise ValueError(f"La colonna {name} deve essere un indice intero non negativo.")
        return value

    timestamp_column = column_index("timestamp_column")
    date_column = column_index("date_column")
    time_column = column_index("time_column")
    value_column = column_index("value_column")
    if value_column is None:
        raise ValueError("Selezionare la colonna del valore LAeq.")
    if (timestamp_column is None) == (date_column is None or time_column is None):
        raise ValueError("Selezionare una colonna data/ora oppure le colonne separate data e ora.")
    time_columns = [column for column in (timestamp_column, date_column, time_column) if column is not None]
    if value_column in time_columns:
        raise ValueError("La colonna LAeq deve essere distinta da quelle di data e ora.")

    decimal = profile.get("decimal")
    if decimal not in ("auto", ".", ","):
        raise ValueError("Il separatore decimale deve essere automatico, punto o virgola.")
    timestamp_format = profile.get("timestamp_format", "auto")
    if not isinstance(timestamp_format, str) or len(timestamp_format) > 80:
        raise ValueError("Il formato data/ora non è valido.")

    return {
        "delimiter": delimiter,
        "skiprows": skiprows,
        "has_header": has_header,
        "timestamp_column": timestamp_column,
        "date_column": date_column,
        "time_column": time_column,
        "value_column": value_column,
        "decimal": decimal,
        "timestamp_format": timestamp_format or "auto",
    }


def detect_arpa_format(file_path):
    with open(file_path, "r", encoding="latin1") as file:
        for line_number, line in enumerate(file):
            if line_number >= 100000:
                break
            for delimiter in DELIMITERS:
                try:
                    fields = next(csv.reader([line], delimiter=delimiter, skipinitialspace=True))
                except csv.Error:
                    continue
                fields = [field.strip() for field in fields]
                for value_column, value in enumerate(fields):
                    if not _number(value):
                        continue
                    for timestamp_column, timestamp in enumerate(fields):
                        if timestamp_column == value_column:
                            continue
                        timestamp_format = _matched_format(timestamp, TIMESTAMP_FORMATS)
                        if timestamp_format:
                            return {
                                **DEFAULT_PROFILE,
                                "delimiter": delimiter,
                                "skiprows": line_number,
                                "timestamp_column": timestamp_column,
                                "value_column": value_column,
                                "decimal": "," if "," in value else ".",
                                "timestamp_format": timestamp_format,
                            }
                    for date_column, date_value in enumerate(fields):
                        date_format = _matched_format(date_value, DATE_FORMATS)
                        if not date_format:
                            continue
                        for time_column, time_value in enumerate(fields):
                            if time_column == date_column:
                                continue
                            time_format = _matched_format(time_value, TIME_FORMATS)
                            if not time_format:
                                continue
                            for value_column, value in enumerate(fields):
                                if value_column in (date_column, time_column) or not _number(value):
                                    continue
                                return {
                                    **DEFAULT_PROFILE,
                                    "delimiter": delimiter,
                                    "skiprows": line_number,
                                    "timestamp_column": None,
                                    "date_column": date_column,
                                    "time_column": time_column,
                                    "value_column": value_column,
                                    "decimal": "," if "," in value else ".",
                                    "timestamp_format": f"{date_format} {time_format}",
                                }
    return None


def parse_arpa_file(file_path, profile, limit=None):
    profile = validate_arpa_profile(profile)
    frame = pd.read_csv(
        file_path,
        sep=profile["delimiter"],
        skiprows=profile["skiprows"],
        header=0 if profile["has_header"] else None,
        engine="python",
        encoding="latin1",
        dtype=str,
        keep_default_na=False,
        nrows=limit,
    )
    if frame.empty:
        raise ValueError("Non ci sono righe di misura dopo l'intestazione.")
    try:
        if profile["timestamp_column"] is not None:
            date_time = frame.iloc[:, profile["timestamp_column"]].astype(str).str.strip()
        else:
            date_values = frame.iloc[:, profile["date_column"]].astype(str).str.strip()
            time_values = frame.iloc[:, profile["time_column"]].astype(str).str.strip()
            date_time = date_values + " " + time_values
        level_values = frame.iloc[:, profile["value_column"]].astype(str).str.strip()
    except IndexError as exc:
        raise ValueError("Una colonna indicata non esiste nel file.") from exc

    date_format = profile["timestamp_format"]
    if date_format == "auto":
        timestamps = pd.to_datetime(date_time, format="mixed", dayfirst=True, errors="coerce")
    else:
        timestamps = pd.to_datetime(date_time, format=date_format, errors="coerce")

    decimal = profile["decimal"]
    if decimal == "auto":
        first_value = next((value for value in level_values if value), "")
        decimal = "," if "," in first_value and (
            "." not in first_value or first_value.rfind(",") > first_value.rfind(".")
        ) else "."
    if decimal == ",":
        level_values = level_values.str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
    else:
        level_values = level_values.str.replace(",", "", regex=False)
    levels = pd.to_numeric(level_values, errors="coerce")

    invalid = timestamps.isna() | levels.isna()
    if invalid.any():
        row_number = int(invalid[invalid].index[0]) + profile["skiprows"] + 1
        raise ValueError(f"Data/ora o valore LAeq non valido alla riga {row_number}.")
    return pd.DataFrame({
        "Time": timestamps.dt.strftime("%d/%m/%Y %H:%M:%S"),
        "LAeq": levels,
    })


def preview_arpa_file(file_path, profile=None):
    path = Path(file_path)
    with path.open("rb") as file:
        sample_bytes = file.read(65536)
    try:
        sample_text = sample_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        sample_text = sample_bytes.decode("latin1")
    raw_preview = sample_text.splitlines()[:20]

    chosen_profile = profile
    if chosen_profile is None:
        chosen_profile = detect_arpa_format(path)
    if chosen_profile is None:
        return {
            "recognized": False,
            "profile": DEFAULT_PROFILE.copy(),
            "raw_preview": raw_preview,
            "sample": [],
            "message": "Formato non rilevato automaticamente. Imposta i campi e prova l'anteprima.",
        }
    try:
        chosen_profile = validate_arpa_profile(chosen_profile)
        sample = parse_arpa_file(path, chosen_profile, limit=10)
    except (ValueError, OSError, pd.errors.ParserError) as exc:
        return {
            "recognized": False,
            "profile": chosen_profile if isinstance(chosen_profile, dict) else DEFAULT_PROFILE.copy(),
            "raw_preview": raw_preview,
            "sample": [],
            "message": str(exc),
        }
    return {
        "recognized": True,
        "profile": chosen_profile,
        "raw_preview": raw_preview,
        "sample": sample.to_dict("records"),
        "message": "Formato interpretabile. Approva per salvarlo nella configurazione.",
    }

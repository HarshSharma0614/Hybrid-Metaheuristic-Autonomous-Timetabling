"""
ml/data/ingestion.py - Safe multi-format tabular file ingestion, content
validation, ZIP inspection, encoding/delimiter detection, leading-zero ID
preservation, and fault-isolated batch profiling.

Supports: .csv, .tsv, .xlsx, .xls, .json, .parquet (if pyarrow/fastparquet
installed), and .zip bundles of supported tabular files.
Explicitly rejects PDF, images, Word documents, executables, and binaries.
"""
import csv
import hashlib
import io
import json
import os
import re
import secrets
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import pandas as pd

from ml.config import (
    MAX_BATCH_FILES,
    MAX_COLS_PER_FILE,
    MAX_FILE_SIZE_BYTES,
    MAX_ROWS_PER_FILE,
    MAX_ZIP_EXTRACT_BYTES,
    PRIVATE_UPLOADS_DIR,
    SUPPORTED_EXTENSIONS,
    TABULAR_EXTENSIONS,
)
from ml.data.schemas import detect_pii_columns, normalize_col, recommend_task_from_columns

SUPPORTED_LABEL = ", ".join(SUPPORTED_EXTENSIONS)

# Magic byte signatures for unsupported / dangerous binary formats
DISALLOWED_MAGIC = (
    (b"%PDF-", "PDF documents are not supported as structured ML training datasets."),
    (b"\x89PNG\r\n\x1a\n", "PNG image files are not supported as structured ML training datasets."),
    (b"\xff\xd8\xff", "JPEG image files are not supported as structured ML training datasets."),
    (b"GIF87a", "GIF image files are not supported as structured ML training datasets."),
    (b"GIF89a", "GIF image files are not supported as structured ML training datasets."),
    (b"MZ", "Executable binary files are blocked for security."),
    (b"\x7fELF", "Executable binary files are blocked for security."),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", None),  # OLE2: allowed only for .xls, rejected for .doc
)

DISALLOWED_INNER_EXTENSIONS = {
    ".exe", ".dll", ".bat", ".cmd", ".ps1", ".sh", ".vbs", ".js", ".py",
    ".php", ".jar", ".msi", ".com", ".scr", ".pdf", ".doc", ".docx",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".mp4", ".mp3",
}

LEADING_ZERO_RE = re.compile(r"^0\d+$")
DATE_LIKE_RE = re.compile(r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}|^\d{1,2}[-/]\d{1,2}[-/]\d{2,4}$")


class IngestionError(ValueError):
    """Raised for invalid, unsafe, or unsupported dataset files."""


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_original_name(filename: str) -> str:
    base = Path(str(filename or "upload")).name
    cleaned = re.sub(r"[^A-Za-z0-9._\- ]+", "_", base).strip()
    return cleaned[:180] or "upload.csv"


def _is_docx_zip(raw: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            return "word/document.xml" in names
    except Exception:
        return False


def _is_xlsx_zip(raw: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = set(zf.namelist())
            return "xl/workbook.xml" in names or "[Content_Types].xml" in names and any(
                n.startswith("xl/") for n in names
            )
    except Exception:
        return False


def validate_file_content(filename: str, raw: bytes, max_bytes: int = MAX_FILE_SIZE_BYTES) -> str:
    """
    Validate extension AND actual binary content. Returns normalized format key
    ('csv', 'tsv', 'xlsx', 'xls', 'json', 'parquet', 'zip') or raises IngestionError.
    """
    if not raw:
        raise IngestionError("File is empty (0 bytes).")
    if len(raw) > max_bytes:
        mb = round(max_bytes / (1024 * 1024), 1)
        raise IngestionError(f"File exceeds the configured {mb} MB per-file limit.")

    ext = Path(filename or "").suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise IngestionError(
            f"Unsupported file type '{ext or 'none'}'. Supported formats: {SUPPORTED_LABEL}."
        )

    head = raw[:16]
    for sig, msg in DISALLOWED_MAGIC:
        if head.startswith(sig):
            if msg is not None:
                raise IngestionError(f"{msg} Supported formats: {SUPPORTED_LABEL}.")
            if ext != ".xls":
                raise IngestionError(f"Binary OLE document rejected. Supported formats: {SUPPORTED_LABEL}.")

    if ext == ".xlsx":
        if not head.startswith(b"PK") or not _is_xlsx_zip(raw):
            raise IngestionError("File has .xlsx extension but is not a valid Excel workbook.")
        return "xlsx"

    if ext == ".xls":
        if not head.startswith(b"\xd0\xcf\x11\xe0"):
            raise IngestionError("File has .xls extension but is not a valid legacy Excel file.")
        return "xls"

    if ext == ".zip":
        if not head.startswith(b"PK"):
            raise IngestionError("File has .zip extension but is not a valid ZIP archive.")
        if _is_docx_zip(raw):
            raise IngestionError(f"Word (.docx) files are not supported. Supported formats: {SUPPORTED_LABEL}.")
        return "zip"

    if ext == ".parquet":
        if not (raw[:4] == b"PAR1" and raw[-4:] == b"PAR1"):
            raise IngestionError("File has .parquet extension but does not have valid Parquet magic bytes.")
        return "parquet"

    if ext == ".json":
        if b"\x00" in raw[:4096]:
            raise IngestionError("Binary content detected inside .json file.")
        return "json"

    # CSV / TSV: reject binary blobs containing NUL bytes
    if b"\x00" in raw[:8192]:
        raise IngestionError(f"Binary content detected inside {ext} file. Supported formats: {SUPPORTED_LABEL}.")
    return "tsv" if ext == ".tsv" else "csv"


def detect_encoding_and_delimiter(raw: bytes, fmt: str = "csv") -> Tuple[str, str, List[str]]:
    """Detect text encoding and CSV/TSV delimiter with visible warnings if uncertain."""
    warnings: List[str] = []
    encoding = "utf-8"
    if raw.startswith(b"\xef\xbb\xbf"):
        encoding = "utf-8-sig"
    else:
        decoded = None
        for enc in ("utf-8", "cp1252", "latin-1"):
            try:
                raw[:65536].decode(enc)
                decoded = enc
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            encoding = "latin-1"
            warnings.append("Encoding detection was uncertain; decoded with latin-1 fallback.")
        else:
            encoding = decoded
            if encoding != "utf-8":
                warnings.append(f"Detected non-UTF-8 encoding ({encoding}); verify special characters in preview.")

    if fmt == "tsv":
        return encoding, "\t", warnings

    sample = raw[:16384].decode(encoding, errors="replace")
    first_lines = "\n".join(sample.splitlines()[:15])
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(first_lines, delimiters=",;\t|")
        delimiter = dialect.delimiter
        if delimiter != ",":
            warnings.append(f"Detected non-comma delimiter '{repr(delimiter)}'.")
    except csv.Error:
        counts = {d: first_lines.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)
        if counts[best] > 0:
            delimiter = best
            if delimiter != ",":
                warnings.append(f"Delimiter sniffer was uncertain; fell back to '{delimiter}'.")
        else:
            warnings.append("Could not detect delimiter confidently; defaulted to comma ','.")
    return encoding, delimiter, warnings


def list_excel_sheets(path: Path) -> List[Dict]:
    """Return sheet names and dimensions (rows, cols) for an Excel workbook."""
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    sheets = []
    try:
        for name in wb.sheetnames:
            ws = wb[name]
            sheets.append({
                "name": name,
                "max_row": max(0, (ws.max_row or 0) - 1),
                "max_col": ws.max_column or 0,
            })
    finally:
        wb.close()
    return sheets


def load_dataframe(
    path: Path,
    file_format: str,
    sheet_name: Optional[str] = None,
    max_rows: int = MAX_ROWS_PER_FILE,
) -> Tuple[pd.DataFrame, Dict]:
    """
    Load a supported tabular file as a pandas DataFrame while preserving
    string identifiers and leading zeros (e.g., '00123' stays '00123').
    Returns (df, meta_dict).
    """
    meta: Dict = {"warnings": [], "sheets": [], "selected_sheet": sheet_name}

    if file_format in ("csv", "tsv"):
        raw = path.read_bytes()
        enc, delim, warns = detect_encoding_and_delimiter(raw, file_format)
        meta["encoding"] = enc
        meta["delimiter"] = delim
        meta["warnings"].extend(warns)
        try:
            df = pd.read_csv(
                path,
                sep=delim,
                encoding=enc,
                dtype=str,
                keep_default_na=True,
                na_values=["", "NA", "N/A", "null", "NULL", "None", "nan", "NaN"],
                nrows=max_rows + 1,
                engine="python" if delim not in (",", "\t") else "c",
            )
        except Exception as exc:
            raise IngestionError(f"Malformed {file_format.upper()} file: {exc}") from exc

    elif file_format in ("xlsx", "xls"):
        if file_format == "xlsx":
            sheets = list_excel_sheets(path)
            meta["sheets"] = sheets
            chosen = sheet_name if (sheet_name and any(s["name"] == sheet_name for s in sheets)) else (
                sheets[0]["name"] if sheets else 0
            )
            meta["selected_sheet"] = chosen
            try:
                df = pd.read_excel(path, sheet_name=chosen, dtype=str, engine="openpyxl", nrows=max_rows + 1)
            except Exception as exc:
                raise IngestionError(f"Could not read Excel sheet '{chosen}': {exc}") from exc
        else:
            try:
                xl = pd.ExcelFile(path)
                meta["sheets"] = [{"name": n, "max_row": None, "max_col": None} for n in xl.sheet_names]
                chosen = sheet_name if sheet_name in xl.sheet_names else xl.sheet_names[0]
                meta["selected_sheet"] = chosen
                df = xl.parse(chosen, dtype=str)
            except ImportError as exc:
                raise IngestionError("Legacy .xls support requires optional 'xlrd'. Please save as .xlsx or .csv.") from exc
            except Exception as exc:
                raise IngestionError(f"Could not read .xls file: {exc}") from exc

    elif file_format == "json":
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            raise IngestionError(f"Malformed JSON file: {exc}") from exc
        records = None
        if isinstance(payload, list):
            records = payload
        elif isinstance(payload, dict):
            for key in ("records", "data", "rows", "items"):
                if isinstance(payload.get(key), list):
                    records = payload[key]
                    break
            if records is None and all(isinstance(v, list) for v in payload.values()):
                df = pd.DataFrame(payload).astype(object)
                records = df.to_dict(orient="records")
        if records is None or not isinstance(records, list):
            raise IngestionError("JSON must be an array of objects or an object containing a 'records'/'data'/'rows' array.")
        if records and not isinstance(records[0], dict):
            raise IngestionError("JSON array elements must be tabular key/value objects.")
        df = pd.DataFrame(records[: max_rows + 1])
        for col in df.columns:
            df[col] = df[col].map(lambda v: None if pd.isna(v) else str(v))

    elif file_format == "parquet":
        try:
            df = pd.read_parquet(path)
        except ImportError as exc:
            raise IngestionError(
                "Parquet files require an optional engine ('pyarrow' or 'fastparquet'). "
                "Install pyarrow or export as CSV/XLSX."
            ) from exc
        except Exception as exc:
            raise IngestionError(f"Could not read Parquet file: {exc}") from exc
        for col in df.columns:
            df[col] = df[col].map(lambda v: None if pd.isna(v) else str(v))
    else:
        raise IngestionError(f"Unsupported tabular format: {file_format}")

    # Strip whitespace around column names and enforce limits
    df.columns = [str(c).strip() for c in df.columns]
    if len(df.columns) == 0:
        raise IngestionError("File contains no columns.")
    if len(df.columns) > MAX_COLS_PER_FILE:
        raise IngestionError(f"File has {len(df.columns)} columns (limit: {MAX_COLS_PER_FILE}).")
    if len(df) > max_rows:
        df = df.iloc[:max_rows].copy()
        meta["warnings"].append(f"Row count exceeded {max_rows:,}; truncated for safety.")

    return df, meta


def _infer_column_profile(series: pd.Series, col_name: str) -> Dict:
    non_null = series.dropna().astype(str).map(str.strip)
    non_null = non_null[non_null != ""]
    total = len(series)
    missing = total - len(non_null)
    unique = int(non_null.nunique()) if len(non_null) else 0
    leading_zeros = int(non_null.map(lambda v: bool(LEADING_ZERO_RE.match(v))).sum()) if len(non_null) else 0

    inferred = "string"
    date_format_hint = None
    if len(non_null):
        if leading_zeros > 0:
            inferred = "string_id"
        else:
            num = pd.to_numeric(non_null, errors="coerce")
            num_ratio = num.notna().mean()
            if num_ratio >= 0.9:
                is_int = (num.dropna() % 1 == 0).all()
                inferred = "integer" if is_int else "float"
            else:
                date_hits = non_null.head(50).map(lambda v: bool(DATE_LIKE_RE.match(v))).mean()
                if date_hits >= 0.8:
                    parsed = pd.to_datetime(non_null.head(50), errors="coerce", format="mixed")
                    if parsed.notna().mean() >= 0.8:
                        inferred = "date"
                        sample_v = str(non_null.iloc[0])
                        date_format_hint = "YYYY-MM-DD" if re.match(r"^\d{4}-", sample_v) else "mixed_date"
                elif unique <= max(20, int(len(non_null) * 0.25)):
                    inferred = "categorical"

    likely_key = (
        inferred in ("string_id", "string", "integer", "categorical")
        and len(non_null) > 0
        and any(k in normalize_col(col_name) for k in ("id", "code", "ref", "key", "course", "section", "term", "student", "teacher"))
    )

    return {
        "name": col_name,
        "inferred_type": inferred,
        "missing_count": int(missing),
        "missing_pct": round(100.0 * missing / max(1, total), 1),
        "unique_count": unique,
        "has_leading_zeros": leading_zeros > 0,
        "date_format_hint": date_format_hint,
        "likely_join_key": bool(likely_key),
        "sample_values": [str(v)[:40] for v in non_null.head(3).tolist()],
    }


def profile_dataframe(df: pd.DataFrame, meta: Optional[Dict] = None) -> Dict:
    """Compute a complete, non-sensitive structural profile of a loaded DataFrame."""
    meta = dict(meta or {})
    columns_profile = [_infer_column_profile(df[c], c) for c in df.columns]
    dup_rows = int(df.duplicated().sum()) if len(df) else 0
    sample_dicts = df.head(25).fillna("").to_dict(orient="records")
    pii_warnings = detect_pii_columns(list(df.columns), sample_dicts)
    pii_col_names = {p["column"] for p in pii_warnings}

    # Redact PII sample values in stored profile so personal data never lands in manifests/logs
    for cp in columns_profile:
        if cp["name"] in pii_col_names:
            cp["sample_values"] = ["[REDACTED_PII]"]

    preview_rows = []
    for row in df.head(5).fillna("").to_dict(orient="records"):
        safe_row = {k: ("[REDACTED_PII]" if k in pii_col_names else str(v)[:60]) for k, v in row.items()}
        preview_rows.append(safe_row)

    task_rec = recommend_task_from_columns(list(df.columns))
    return {
        "row_count": int(len(df)),
        "col_count": int(len(df.columns)),
        "duplicate_rows": dup_rows,
        "columns": columns_profile,
        "likely_join_keys": [c["name"] for c in columns_profile if c["likely_join_key"]],
        "pii_warnings": pii_warnings,
        "warnings": list(meta.get("warnings") or []),
        "sheets": meta.get("sheets") or [],
        "selected_sheet": meta.get("selected_sheet"),
        "encoding": meta.get("encoding"),
        "delimiter": meta.get("delimiter"),
        "recommended_task": task_rec["recommended_task"],
        "task_scores": task_rec["scores"],
        "preview_rows": preview_rows,
    }


def extract_zip_safely(raw_zip: bytes, max_total_bytes: int = MAX_ZIP_EXTRACT_BYTES) -> Tuple[List[Tuple[str, bytes]], List[Dict]]:
    """
    Safely inspect and extract supported tabular files from a ZIP archive.
    Protects against Zip-Slip path traversal, zip bombs, and executable payloads.
    Returns (valid_entries[(name, bytes)], rejected_entries[{filename, reason}]).
    """
    valid: List[Tuple[str, bytes]] = []
    rejected: List[Dict] = []
    total_bytes = 0

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_zip))
    except zipfile.BadZipFile as exc:
        raise IngestionError("Archive is not a valid ZIP file.") from exc

    with zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            member_name = info.filename
            # Path traversal protection (Zip-Slip)
            norm = member_name.replace("\\", "/")
            if norm.startswith("/") or ".." in norm.split("/") or ":" in norm:
                rejected.append({"filename": Path(member_name).name, "reason": "Blocked unsafe path traversal entry in ZIP."})
                continue
            if Path(norm).name.startswith(".") or "__MACOSX" in norm.split("/"):
                continue

            ext = Path(norm).suffix.lower()
            if ext in DISALLOWED_INNER_EXTENSIONS or ext not in TABULAR_EXTENSIONS:
                rejected.append({
                    "filename": Path(norm).name,
                    "reason": f"Ignored/rejected unsupported entry '{ext or 'no-ext'}' inside ZIP.",
                })
                continue

            if info.file_size > MAX_FILE_SIZE_BYTES:
                rejected.append({"filename": Path(norm).name, "reason": "Inner file exceeds size limit."})
                continue

            total_bytes += info.file_size
            if total_bytes > max_total_bytes:
                raise IngestionError("ZIP archive uncompressed size exceeds safety limit.")

            if len(valid) >= MAX_BATCH_FILES:
                rejected.append({"filename": Path(norm).name, "reason": f"Exceeded max {MAX_BATCH_FILES} files per batch."})
                continue

            data = zf.read(info)
            valid.append((safe_original_name(Path(norm).name), data))

    if not valid and not rejected:
        raise IngestionError("ZIP archive contains no supported tabular files.")
    return valid, rejected


def ingest_upload_batch(
    file_items: Sequence[Tuple[str, bytes]],
    batch_uid: str,
    storage_root: Optional[Path] = None,
    max_file_bytes: int = MAX_FILE_SIZE_BYTES,
) -> Dict:
    """
    Fault-isolated ingestion of 1..N uploaded files into immutable private storage.
    Never crashes the whole batch if one file is invalid/corrupt: records per-file
    errors and continues inspecting valid files.
    """
    root = Path(storage_root) if storage_root else PRIVATE_UPLOADS_DIR
    raw_dir = root / batch_uid / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    expanded: List[Tuple[str, bytes]] = []
    results: List[Dict] = []

    if len(file_items) > MAX_BATCH_FILES:
        raise IngestionError(f"Too many files in one batch (maximum {MAX_BATCH_FILES}).")

    for orig_name, raw_bytes in file_items:
        safe_name = safe_original_name(orig_name)
        try:
            fmt = validate_file_content(safe_name, raw_bytes, max_bytes=max_file_bytes)
        except IngestionError as exc:
            results.append({
                "original_filename": safe_name,
                "stored_filename": "",
                "file_format": Path(safe_name).suffix.lower().lstrip(".") or "unknown",
                "file_size_bytes": len(raw_bytes),
                "sha256": sha256_bytes(raw_bytes),
                "status": "INVALID_FILE",
                "error_message": str(exc),
                "row_count": 0,
                "col_count": 0,
                "profile": {"warnings": [str(exc)]},
            })
            continue

        if fmt == "zip":
            try:
                inner_valid, inner_rejected = extract_zip_safely(raw_bytes)
                for rej in inner_rejected:
                    results.append({
                        "original_filename": rej["filename"],
                        "stored_filename": "",
                        "file_format": Path(rej["filename"]).suffix.lower().lstrip(".") or "unknown",
                        "file_size_bytes": 0,
                        "sha256": sha256_bytes(rej["filename"].encode()),
                        "status": "INVALID_FILE",
                        "error_message": rej["reason"],
                        "row_count": 0,
                        "col_count": 0,
                        "profile": {"warnings": [rej["reason"]]},
                    })
                expanded.extend(inner_valid)
            except IngestionError as exc:
                results.append({
                    "original_filename": safe_name,
                    "stored_filename": "",
                    "file_format": "zip",
                    "file_size_bytes": len(raw_bytes),
                    "sha256": sha256_bytes(raw_bytes),
                    "status": "INVALID_FILE",
                    "error_message": str(exc),
                    "row_count": 0,
                    "col_count": 0,
                    "profile": {"warnings": [str(exc)]},
                })
        else:
            expanded.append((safe_name, raw_bytes))

    for safe_name, raw_bytes in expanded:
        digest = sha256_bytes(raw_bytes)
        try:
            fmt = validate_file_content(safe_name, raw_bytes, max_bytes=max_file_bytes)
            stored_name = f"{secrets.token_hex(12)}.{fmt}"
            stored_path = raw_dir / stored_name
            stored_path.write_bytes(raw_bytes)

            df, meta = load_dataframe(stored_path, fmt)
            profile = profile_dataframe(df, meta)
            results.append({
                "original_filename": safe_name,
                "stored_filename": stored_name,
                "stored_path": str(stored_path),
                "file_format": fmt,
                "file_size_bytes": len(raw_bytes),
                "sha256": digest,
                "selected_sheet": profile.get("selected_sheet"),
                "status": "INSPECTED",
                "error_message": None,
                "row_count": profile["row_count"],
                "col_count": profile["col_count"],
                "profile": profile,
            })
        except IngestionError as exc:
            results.append({
                "original_filename": safe_name,
                "stored_filename": "",
                "file_format": Path(safe_name).suffix.lower().lstrip(".") or "unknown",
                "file_size_bytes": len(raw_bytes),
                "sha256": digest,
                "selected_sheet": None,
                "status": "INVALID_FILE",
                "error_message": str(exc),
                "row_count": 0,
                "col_count": 0,
                "profile": {"warnings": [str(exc)]},
            })
        except Exception as exc:
            results.append({
                "original_filename": safe_name,
                "stored_filename": "",
                "file_format": Path(safe_name).suffix.lower().lstrip(".") or "unknown",
                "file_size_bytes": len(raw_bytes),
                "sha256": digest,
                "selected_sheet": None,
                "status": "INVALID_FILE",
                "error_message": f"Unexpected parsing error: {type(exc).__name__}",
                "row_count": 0,
                "col_count": 0,
                "profile": {"warnings": [f"Unexpected parsing error: {type(exc).__name__}"]},
            })

    valid_count = sum(1 for r in results if r["status"] == "INSPECTED")
    invalid_count = sum(1 for r in results if r["status"] != "INSPECTED")
    batch_fp = hashlib.sha256("|".join(sorted(r["sha256"] for r in results)).encode()).hexdigest()

    return {
        "batch_uid": batch_uid,
        "raw_dir": str(raw_dir),
        "files": results,
        "valid_count": valid_count,
        "invalid_count": invalid_count,
        "fingerprint": batch_fp,
        "status": "INVALID_FILE" if valid_count == 0 else "NEEDS_COLUMN_MAPPING",
    }

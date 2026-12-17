"""Generate the checksum index only after staging the selected publication files."""
import csv
import hashlib
from pathlib import Path


def write_manifest(directory, names):
    root = Path(directory)
    rows = []
    for name in sorted(names):
        if name == "file_manifest.csv" or Path(name).name != name:
            raise ValueError(f"Invalid publication filename: {name}")
        path = root/name
        data = path.read_bytes()
        if path.suffix in {".csv", ".md"} and b"\r\n" in data:
            data = data.replace(b"\r\n", b"\n")
            path.write_bytes(data)
        rows.append((name, len(data), hashlib.sha256(data).hexdigest()))
    with (root/"file_manifest.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(["file", "bytes", "sha256"])
        writer.writerows(rows)

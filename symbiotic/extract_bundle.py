"""Unpack the official archive on a case-sensitive Linux filesystem."""
import hashlib
from pathlib import Path
import stat
import sys
import zipfile

archive, destination = map(Path, sys.argv[1:])
with archive.open("rb") as stream:
    digest = hashlib.file_digest(stream, "md5").hexdigest() if hasattr(hashlib, "file_digest") else hashlib.md5(stream.read()).hexdigest()
if digest != "d1bea40cb82da92b42a97437a8a0b966":
    raise ValueError("Archive does not match Zenodo record 17698724")
with zipfile.ZipFile(archive) as bundle:
    for item in bundle.infolist():
        mode = item.external_attr >> 16
        if stat.S_IFMT(mode) not in (stat.S_IFREG, stat.S_IFDIR) or ".." in Path(item.filename).parts:
            raise ValueError(f"Unexpected archive entry: {item.filename}")
        path = Path(bundle.extract(item, destination))
        path.chmod(mode & 0o777)

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Literal

from .paths import DEFAULTS_DIR

MediaKind = Literal["gifs", "sounds", "fonts"]
KINDS = {
    "gifs": {".gif", ".webp", ".png", ".apng", ".jpg", ".jpeg", ".webm", ".mp4"},
    "sounds": {".mp3", ".wav", ".ogg"},
    "fonts": {".ttf", ".otf", ".woff", ".woff2"},
}
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_CHUNK = 1024 * 1024

_UNSAFE = re.compile(r"[^A-Za-z0-9._ ()-]+")


class MediaError(ValueError):
    pass


class MediaTooLarge(MediaError):
    MESSAGE = f"Filen är för stor (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB)"

    def __init__(self) -> None:
        super().__init__(self.MESSAGE)


@dataclass
class MediaFile:
    name: str
    kind: str
    size: int

    @property
    def url(self) -> str:
        return f"/media/{self.kind}/{self.name}"

    def to_dict(self) -> dict:
        return {"name": self.name, "kind": self.kind, "size": self.size, "url": self.url}


class MediaLibrary:
    def __init__(self, root: Path):
        self.root = root
        for kind in KINDS:
            (root / kind).mkdir(parents=True, exist_ok=True)

    def install_defaults(self) -> None:
        """Copy bundled media on first run (never overwrites user files)."""
        for kind in KINDS:
            src = DEFAULTS_DIR / kind
            if not src.is_dir():
                continue
            for file in src.iterdir():
                target = self.root / kind / file.name
                if file.is_file() and not target.exists():
                    shutil.copy2(file, target)

    def dir(self, kind: str) -> Path:
        if kind not in KINDS:
            raise MediaError(f"Okänd mediatyp: {kind}")
        return self.root / kind

    def list(self, kind: str) -> list[MediaFile]:
        folder = self.dir(kind)
        return sorted(
            (MediaFile(f.name, kind, f.stat().st_size) for f in folder.iterdir()
             if f.is_file() and f.suffix.lower() in KINDS[kind]),
            key=lambda m: m.name.lower(),
        )

    def path(self, kind: str, name: str) -> Path | None:
        safe = Path(name).name
        if not safe or safe != name:
            return None
        candidate = self.dir(kind) / safe
        return candidate if candidate.is_file() else None

    def save(self, kind: str, filename: str, source: BinaryIO) -> MediaFile:
        """Streams `source` into the library; the file only appears once it is complete."""
        folder = self.dir(kind)
        name = _UNSAFE.sub("_", Path(filename or "").name).strip(" .")
        suffix = Path(name).suffix.lower()
        if not name or suffix not in KINDS[kind]:
            raise MediaError(f"Filtypen stöds inte för {kind}: {', '.join(sorted(KINDS[kind]))}")
        fd, tmp_name = tempfile.mkstemp(dir=folder, prefix=".upload-", suffix=".part")
        try:
            size = 0
            with os.fdopen(fd, "wb") as out:
                while chunk := source.read(_CHUNK):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise MediaTooLarge()
                    out.write(chunk)
            os.replace(tmp_name, folder / name)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
        return MediaFile(name, kind, size)

    def delete(self, kind: str, name: str) -> bool:
        path = self.path(kind, name)
        if path is None:
            return False
        path.unlink()
        return True

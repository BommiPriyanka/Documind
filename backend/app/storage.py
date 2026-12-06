import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .database import STORAGE


def write_pdf(key: str, data: bytes) -> None:
    STORAGE.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=STORAGE, prefix=".incoming-", delete=False) as stream:
            temp_path = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temp_path.replace(STORAGE / key)
        directory_fd = os.open(STORAGE, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)

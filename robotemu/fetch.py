"""Download a pinned file and check its SHA-256."""
import hashlib
import subprocess

from .paths import DOWNLOADS


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def fetch(name, url, digest, size=None):
    """Return the verified local copy of a pinned download, fetching it if needed."""
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    path = DOWNLOADS / name
    if not path.exists():
        partial = path.with_name(path.name + '.part')
        subprocess.run(['curl', '-fL', '--retry', '3', '--continue-at', '-', '--proto', '=https',
                        '--proto-redir', '=https', '-o', str(partial), url], check=True)
        partial.rename(path)
    if size is not None and path.stat().st_size != size:
        raise SystemExit(f'{name}: size is {path.stat().st_size}, expected {size}')
    actual = sha256(path)
    if actual != digest:
        raise SystemExit(f'{name}: SHA-256 is {actual}, expected {digest}')
    return path

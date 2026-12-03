"""Download a pinned file and check its SHA-256."""
import hashlib
import subprocess

from .paths import DOWNLOADS


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _verify(path, name, size, digest):
    """Remove a file that is not the pinned one, and say why."""
    if size is not None and path.stat().st_size != size:
        problem = f'size is {path.stat().st_size}, expected {size}'
    else:
        actual = sha256(path)
        if actual == digest:
            return
        problem = f'SHA-256 is {actual}, expected {digest}'
    path.unlink()
    raise SystemExit(f'{name}: {problem}. The file was removed; run this again to download it anew.')


def fetch(name, url, digest, size=None):
    """Return the verified local copy of a pinned download, fetching it if needed.

    A download carries its own name only once it is verified: the build scripts unpack what
    they find under that name without checking it again."""
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    path = DOWNLOADS / name
    if not path.exists():
        partial = path.with_name(path.name + '.part')
        subprocess.run(['curl', '-fL', '--retry', '3', '--continue-at', '-', '--proto', '=https',
                        '--proto-redir', '=https', '-o', str(partial), url], check=True)
        _verify(partial, name, size, digest)
        partial.rename(path)
        return path
    _verify(path, name, size, digest)
    return path

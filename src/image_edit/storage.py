from __future__ import annotations

import errno
import hashlib
import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from .config import setting


class EditError(Exception):
    """An operation cannot be completed with the supplied inputs."""


PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"}
RAW_EXTENSIONS = {
    ".3fr", ".arw", ".cr2", ".cr3", ".crw", ".dcr", ".dng", ".erf", ".fff", ".gpr",
    ".iiq", ".kdc", ".mef", ".mos", ".mrw", ".nef", ".nrw", ".orf", ".pef", ".raf",
    ".raw", ".rw2", ".rwl", ".sr2", ".srf", ".srw", ".x3f",
}


def existing_file(path: Path) -> Path:
    path = path.expanduser()
    if not path.is_file():
        raise EditError(f"File not found: {path}")
    return path


def safe_name(name: str) -> str:
    if (
        not name or name in {".", ".."} or name.endswith((" ", "."))
        or any(character in '<>:"/\\|?*' or ord(character) < 32 for character in name)
        or name.split(".", 1)[0].upper() in {
            "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)),
        }
    ):
        raise EditError(f"Filename is unsafe or not portable: {name!r}")
    return name


def same_bytes(first: Path, second: Path) -> bool:
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open("rb") as left, second.open("rb") as right:
        return hashlib.file_digest(left, "sha256").digest() == hashlib.file_digest(right, "sha256").digest()


@contextmanager
def staged_file(destination: Path, *, shared: bool = False):
    if shared:
        temporary = destination.parent / f".image-edit-{uuid4().hex}.tmp"
        # Apply the filesystem's usual creation mask and inherited directory ACL.
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
    else:
        fd, raw_path = tempfile.mkstemp(prefix=".image-edit-", suffix=".tmp", dir=destination.parent)
        temporary = Path(raw_path)
    os.close(fd)
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def reject_case_collision(path: Path) -> None:
    if not path.parent.is_dir():
        return
    for sibling in path.parent.iterdir():
        if sibling.name != path.name and sibling.name.casefold() == path.name.casefold():
            raise EditError(f"Case-insensitive filename collision: {sibling}")


def install_new(temporary: Path, destination: Path) -> None:
    """Publish staged bytes without replacing an existing destination."""
    reject_case_collision(destination)
    if os.name == "nt":
        temporary.rename(destination)
        return
    try:
        os.link(temporary, destination)
    except OSError as error:
        if error.errno not in {errno.EPERM, errno.EACCES, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS}:
            raise
        # Some network filesystems do not expose hard links.
        with destination.open("xb") as output:
            try:
                with temporary.open("rb") as source:
                    shutil.copyfileobj(source, output)
                    output.flush()
                    os.fsync(output.fileno())
            except BaseException:
                output.close()
                destination.unlink(missing_ok=True)
                raise


def write_new(path: Path, content: bytes, *, shared: bool = False) -> None:
    with staged_file(path, shared=shared) as temporary:
        temporary.write_bytes(content)
        install_new(temporary, path)


def copy_new(source: Path, target: Path, *, reuse_identical: bool = False, shared: bool = False) -> bool:
    if target.exists() and reuse_identical and target.is_file() and not target.is_symlink() and same_bytes(source, target):
        return False
    with staged_file(target, shared=shared) as temporary:
        shutil.copyfile(source, temporary)
        install_new(temporary, target)
    return True


def replace_unchanged(path: Path, previous: bytes, new: bytes) -> None:
    """Swap a sidecar only if its contents still match the copy we edited."""
    lock_path = path.with_name(f".{path.name}.image-edit.lock")
    fd = os.open(lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.close(fd)
    try:
        with staged_file(path) as temporary:
            temporary.write_bytes(new)
            if path.is_symlink() or path.read_bytes() != previous:
                raise EditError(f"File changed during editing: {path}")
            shutil.copymode(path, temporary)
            os.replace(temporary, path)
    finally:
        lock_path.unlink(missing_ok=True)


def relative_parts(value: str) -> tuple[str, ...]:
    normalized = value.replace("\\", "/")
    parts = normalized.split("/")
    if not normalized or any(part in {"", ".", ".."} for part in parts):
        raise EditError(f"Expected a path relative to the NAS image root: {value}")
    return tuple(safe_name(part) for part in parts)


def immich_relative(path: str, mount: str = "/photos") -> str:
    if not path:
        raise EditError("Immich did not disclose the original path")
    source = PurePosixPath(path)
    root = PurePosixPath(mount)
    if not root.is_absolute() or not source.is_absolute() or ".." in source.parts or ".." in root.parts:
        raise EditError(f"Invalid Immich path or mount: {path!r}, {mount!r}")
    try:
        relative = source.relative_to(root).as_posix()
    except ValueError as error:
        raise EditError(f"Immich file is outside its configured external library mount {mount}: {path}") from error
    return "/".join(relative_parts(relative))


def unc_parts(path: str) -> list[str]:
    if path.lower().startswith("smb://"):
        url = urlsplit(path)
        if url.username or url.password or url.query or url.fragment or url.port:
            raise EditError("Expected an SMB folder URL without credentials, port or query")
        path = "//" + url.netloc + unquote(url.path)
    normalized = path.replace("\\", "/").rstrip("/")
    if not normalized.startswith("//"):
        raise EditError(f"Expected a UNC or SMB path: {path}")
    parts = normalized[2:].split("/")
    if len(parts) < 2:
        raise EditError(f"Expected an SMB server and share: {path}")
    return list(relative_parts("/".join(parts)))


def nas_relative(path: str, mount: str | None = None) -> str:
    normalized = path.replace("\\", "/").rstrip("/")
    if path.lower().startswith("smb://") or normalized.startswith("//"):
        parts = unc_parts(path)
        roots = [setting("IMAGE_EDIT_NAS_UNC"), *(setting("IMAGE_EDIT_NAS_UNC_ALIASES", "") or "").split(";")]
        native = setting("IMAGE_EDIT_NAS_ROOT")
        if native and native.replace("\\", "/").startswith("//"):
            roots.append(native)
        for entry in filter(None, roots):
            base = unc_parts(entry.strip())
            if [part.casefold() for part in parts[:len(base)]] == [part.casefold() for part in base]:
                return "/".join(parts[len(base):]) or "."
        raise EditError("Recorded SMB path does not match IMAGE_EDIT_NAS_UNC; configure the archive root or pass --dest-dir")
    if normalized.startswith("/"):
        return immich_relative(normalized, mount or setting("IMMICH_EXTERNAL_MOUNT", "/photos"))
    return "/".join(relative_parts(normalized))


def mounted_root(option: Path | None) -> Path:
    override = setting("IMAGE_EDIT_NAS_ROOT")
    if option is None:
        if not override and os.name == "nt":
            override = setting("IMAGE_EDIT_NAS_UNC")
        if not override:
            raise EditError("Set IMAGE_EDIT_NAS_ROOT or pass --nas-root for the locally mounted image archive")
        option = Path(override)
    if not option.expanduser().is_dir():
        raise EditError(f"NAS image root is not mounted or readable: {option}")
    return option.expanduser().resolve(strict=True)


def under_root(root: Path, relative: str) -> Path:
    root = root.resolve(strict=True)
    if relative == ".":
        return root
    candidate = root.joinpath(*relative_parts(relative))
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root):
        raise EditError(f"NAS path escapes the mounted Images directory: {relative}")
    return candidate


def destination_relative(root: Path, value: str) -> str:
    root = root.resolve(strict=True)
    if value == ".":
        return value
    local = Path(value).expanduser()
    if local.is_absolute():
        resolved = local.resolve()
        if resolved.is_relative_to(root):
            if resolved == root:
                return "."
            return "/".join(relative_parts(resolved.relative_to(root).as_posix()))
    return nas_relative(value)

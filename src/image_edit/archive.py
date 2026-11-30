from __future__ import annotations

from pathlib import Path, PurePosixPath

from . import film, xmp
from .storage import (
    EditError, copy_new, destination_relative, reject_case_collision,
    safe_name, same_bytes, under_root, write_new,
)


def select_folder(root: Path, explicit: str | None, *, roll=None, anchor=None) -> str:
    if explicit is not None:
        relative = destination_relative(root, explicit)
    elif roll is not None and roll.get("scanPath"):
        relative = destination_relative(root, roll["scanPath"])
        if not under_root(root, relative).is_dir():
            raise EditError("The Films-Mgr scanPath does not point to an existing mounted folder; pass --dest-dir")
    elif anchor:
        if not under_root(root, anchor).is_file():
            raise EditError("The existing Immich derivative is no longer at its archive path; pass --dest-dir")
        relative = str(PurePosixPath(anchor).parent)
    else:
        raise EditError("No verified output folder. Pass --dest-dir after checking the NAS layout")
    under_root(root, relative)
    return relative


def publish(
    paths: list[Path], root: Path, relative_dir: str, *, changes: dict | None, dry_run: bool,
) -> dict:
    directory = under_root(root, relative_dir)
    if directory.exists() and not directory.is_dir():
        raise EditError(f"Output directory is not a folder: {directory}")
    planned = []
    names = set()
    for source in film.images(paths, allow_raw=False):
        name = safe_name(source.name)
        if name.casefold() in names:
            raise EditError(f"Multiple outputs have the same archive name: {name}")
        names.add(name.casefold())
        relative = (PurePosixPath(relative_dir) / name).as_posix()
        target = under_root(root, relative)
        reject_case_collision(target)
        if target.is_symlink() or (target.exists() and (not target.is_file() or not same_bytes(source, target))):
            raise EditError(f"Different file already exists at archive destination: {target}")
        source_sidecar = xmp.existing_path(source)
        prior_sidecar = xmp.owned_path(target)
        shared_sidecar = xmp.existing_path(target) if prior_sidecar is None else None
        seed = source_sidecar or shared_sidecar
        content = seed.read_bytes() if seed else None
        if changes:
            packet = xmp.Packet(content)
            xmp.update(packet, embedded_tags=xmp.embedded_tags(source), **changes)
            content = packet.bytes()
        companion = xmp.preferred_path(target)
        reject_case_collision(companion)
        if prior_sidecar and (content is None or prior_sidecar.read_bytes() != content):
            raise EditError(f"Different XMP already exists at archive destination: {prior_sidecar}")
        planned.append((source, target, relative, companion, content, prior_sidecar))
    if not dry_run:
        directory.mkdir(parents=True, exist_ok=True)
        for source, target, _, companion, content, prior_sidecar in planned:
            added_sidecar = False
            try:
                if content is not None and prior_sidecar is None:
                    write_new(companion, content, shared=True)
                    added_sidecar = True
                copy_new(source, target, reuse_identical=True, shared=True)
            except BaseException:
                if added_sidecar:
                    companion.unlink(missing_ok=True)
                raise
    return {
        "dryRun": dry_run,
        "folder": str(directory),
        "files": [
            {
                "relativePath": relative, "path": str(target),
                "sidecar": str(prior_sidecar or companion) if content is not None else None,
            }
            for _, target, relative, companion, content, prior_sidecar in planned
        ],
        "immichNext": "Scan the external library, then run Sidecar Discover or Sync if needed",
    }

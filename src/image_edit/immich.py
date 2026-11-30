from __future__ import annotations

import json
from pathlib import Path, PurePosixPath

from . import archive, xmp
from .api import Client, asset_id, uuid
from .storage import (
    EditError, PHOTO_EXTENSIONS, RAW_EXTENSIONS, copy_new, immich_relative, replace_unchanged,
    safe_name, under_root, write_new,
)

MANIFEST = "image-edit-job.json"


def member(asset: dict) -> dict:
    path = asset.get("originalPath") or ""
    filename = asset.get("originalFileName") or PurePosixPath(path).name
    return {
        "id": uuid(asset.get("id")), "file": filename, "path": path, "libraryId": asset.get("libraryId"),
        "isRaw": PurePosixPath(filename).suffix.lower() in RAW_EXTENSIONS,
    }


def stack_id(asset: dict) -> str | None:
    stack = asset.get("stack")
    return uuid(stack["id"]) if isinstance(stack, dict) and stack.get("id") else None


def inspect(client: Client, selector: str, *, by_stack: bool) -> dict:
    if by_stack:
        stack = client.json(f"/stacks/{uuid(selector)}")
        selected = uuid(stack.get("primaryAssetId"))
    else:
        selected = asset_id(selector)
        asset = client.json(f"/assets/{selected}")
        stack = client.json(f"/stacks/{identity}") if (identity := stack_id(asset)) else None
    if stack:
        members = [member(asset) for asset in stack["assets"]]
        if selected not in {asset["id"] for asset in members}:
            raise EditError("Selected photo is no longer in the returned Immich stack")
        return {
            "selectedAssetId": selected, "stackId": uuid(stack.get("id")),
            "primaryAssetId": uuid(stack.get("primaryAssetId")), "members": members,
        }
    return {"selectedAssetId": selected, "stackId": None, "primaryAssetId": selected, "members": [member(asset)]}


def archive_anchor(summary: dict, mount: str) -> str | None:
    matches = {}
    for asset in summary["members"]:
        if PurePosixPath(asset["file"]).suffix.lower() not in PHOTO_EXTENSIONS or not asset["libraryId"]:
            continue
        try:
            matches[asset["id"]] = immich_relative(asset["path"], mount)
        except EditError:
            continue
    if summary["selectedAssetId"] in matches:
        return matches[summary["selectedAssetId"]]
    directories = {PurePosixPath(path).parent for path in matches.values()}
    return next(iter(matches.values())) if len(directories) == 1 else None


def data_bytes(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def fetch(
    client: Client, selector: str, work_dir: Path, *, by_stack: bool,
    raw_id: str | None, nas_root: Path | None, mount: str,
) -> dict:
    summary = inspect(client, selector, by_stack=by_stack)
    raw = [asset for asset in summary["members"] if asset["isRaw"]]
    if raw_id:
        raw = [asset for asset in raw if asset["id"] == uuid(raw_id)]
    if len(raw) != 1:
        raise EditError(f"Expected one RAW candidate; found {len(raw)}. Inspect the stack and pass --raw-id when needed")
    raw_asset = raw[0]
    work_dir = work_dir.expanduser()
    if work_dir.exists() and (not work_dir.is_dir() or any(work_dir.iterdir())):
        raise EditError("Use a new or empty work directory for each download")
    work_dir.mkdir(parents=True, exist_ok=True)
    name = safe_name(raw_asset["file"])
    local_raw = work_dir / name
    sidecar = None
    source = "immich"
    nas_file = None
    if nas_root and raw_asset["libraryId"]:
        relative = immich_relative(raw_asset["path"], mount)
        nas_file = under_root(nas_root, relative)
    if nas_file is not None and nas_file.is_file():
        sidecar = xmp.existing_path(nas_file)
        source = "nas"
    created = []
    try:
        if source == "nas":
            copy_new(nas_file, local_raw)
        else:
            client.download(f"/assets/{raw_asset['id']}/original", local_raw)
        created.append(local_raw)
        local_sidecar = None
        if sidecar is not None:
            local_sidecar = xmp.preferred_path(local_raw)
            copy_new(sidecar, local_sidecar)
            created.append(local_sidecar)
        manifest = {
            "schema": 1, "immichBase": client.base, "mount": mount, "stack": summary,
            "rawAssetId": raw_asset["id"], "rawFile": name,
            "anchor": archive_anchor(summary, mount), "returned": [],
        }
        path = work_dir / MANIFEST
        write_new(path, data_bytes(manifest))
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise
    return {
        "job": str(path), "raw": str(local_raw), "source": source,
        "sidecar": str(local_sidecar) if local_sidecar else None, "archiveAnchor": manifest["anchor"],
    }


def load_job(work_dir: Path) -> tuple[Path, bytes, dict]:
    path = work_dir.expanduser() / MANIFEST
    if not path.is_file() or path.is_symlink():
        raise EditError(f"Expected the job manifest at {path}")
    original = path.read_bytes()
    try:
        manifest = json.loads(original)
    except (ValueError, UnicodeDecodeError) as error:
        raise EditError(f"Invalid job manifest: {path}") from error
    if not isinstance(manifest, dict) or manifest.get("schema") != 1:
        raise EditError(f"Unsupported job manifest: {path}")
    return path, original, manifest


def return_edits(
    work_dir: Path, paths: list[Path], root: Path, *, explicit=None, roll=None, changes=None, dry_run=False,
) -> dict:
    path, before, manifest = load_job(work_dir)
    folder = archive.select_folder(root, explicit, roll=roll, anchor=None if roll else manifest.get("anchor"))
    result = archive.publish(paths, root, folder, changes=changes, dry_run=dry_run)
    if not dry_run:
        known = [*manifest["returned"], *(item["relativePath"] for item in result["files"])]
        manifest["returned"] = list(dict.fromkeys(known))
        after = data_bytes(manifest)
        if after != before:
            replace_unchanged(path, before, after)
    return result


def restack(client: Client, work_dir: Path, output: str, *, apply: bool) -> dict:
    path, before, manifest = load_job(work_dir)
    if manifest["immichBase"] != client.base:
        raise EditError("Use the Immich URL recorded in the work directory for this operation")
    identity = asset_id(output)
    target = client.json(f"/assets/{identity}")
    if not target.get("libraryId"):
        raise EditError("The new image must be indexed from the NAS external library")
    relative = immich_relative(target.get("originalPath"), manifest["mount"])
    if relative not in manifest["returned"]:
        raise EditError(f"The selected Immich image is not a file returned by this job: {relative}")
    current = inspect(client, manifest["rawAssetId"], by_stack=False)
    old = manifest["stack"]
    current_ids = {asset["id"] for asset in current["members"]}
    if not {asset["id"] for asset in old["members"]}.issubset(current_ids):
        raise EditError("The source stack changed since download; review the stack in Immich")
    if current["stackId"] is not None and old["stackId"] is None and any(
        asset["id"] != manifest["rawAssetId"]
        and immich_relative(asset["path"], manifest["mount"]) not in manifest["returned"]
        for asset in current["members"]
    ):
        raise EditError("The previously unstacked RAW now belongs to a stack; review it in Immich")
    result = {"outputAssetId": identity, "primaryAssetId": current["primaryAssetId"], "oldStackId": current["stackId"]}
    if identity in current_ids:
        return {**result, "status": "already-stacked", "stackId": current["stackId"]}
    if stack_id(target) is not None:
        raise EditError("The selected output belongs to another stack")
    if not apply:
        return {**result, "status": "preview", "memberCount": len(current_ids) + 1}
    # In Immich v3, creating with the old primary merges its entire existing stack.
    updated = client.json("/stacks", data={"assetIds": [current["primaryAssetId"], identity]})
    updated_ids = {uuid(asset.get("id")) for asset in updated["assets"]}
    if current_ids | {identity} != updated_ids or updated["primaryAssetId"] != current["primaryAssetId"]:
        raise EditError("Immich returned unexpected stack membership; review it before retrying")
    manifest["stack"] = {
        "selectedAssetId": old["selectedAssetId"], "stackId": uuid(updated["id"]),
        "primaryAssetId": uuid(updated["primaryAssetId"]), "members": [member(asset) for asset in updated["assets"]],
    }
    replace_unchanged(path, before, data_bytes(manifest))
    return {**result, "status": "linked", "stackId": updated["id"], "memberCount": len(updated_ids)}

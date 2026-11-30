from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import quote

from . import xmp
from .api import Client, query
from .storage import EditError, PHOTO_EXTENSIONS, RAW_EXTENSIONS, existing_file


def tag_component(value) -> str:
    return str(value).strip().replace("/", "／").replace("|", "｜")


def lookup_roll(client: Client, code: str) -> dict:
    code = xmp.text_value(code)
    shots = client.json(query("/shots", rollCode=code))
    if not isinstance(shots, list):
        raise EditError("Unexpected Films-Mgr response to roll lookup")
    matching = [shot for shot in shots if shot.get("rollCode", "").casefold() == code.casefold()]
    if len(matching) != 1:
        raise EditError(f"Expected exactly one Films-Mgr roll with code {code!r}; found {len(matching)}")
    shot = matching[0]
    variant_id = shot.get("variantId")
    if type(variant_id) is not int or variant_id < 1:
        raise EditError("Films-Mgr roll has no usable film stock ID")
    variant = client.json(f"/variants/{variant_id}")
    camera = {}
    camera_id = shot.get("cameraId")
    if type(camera_id) is int and camera_id > 0:
        camera = client.json(f"/cameras/{camera_id}")
    record_url = client.base.removesuffix("/api/v1") + "/#shots?rollCode=" + quote(shot["rollCode"], safe="")
    fields = {
        "RollCode": shot["rollCode"], "Brand": variant.get("brand"), "Stock": variant.get("name"),
        "Format": variant.get("format"), "BoxSpeed": variant.get("iso"), "ExposureIndex": shot.get("exposureIndex"),
        "Camera": camera.get("name") or shot.get("camera"), "CameraMake": camera.get("brand"),
        "CameraModel": camera.get("model"), "FrameFormat": camera.get("frameFormat"),
        "ShotStartMonth": shot.get("shotStartMonth"), "ShotEndMonth": shot.get("shotEndMonth"),
        "DevelopedOn": shot.get("developedOn"), "DeveloperRecipe": shot.get("developmentRecipe"),
        "DevelopmentTemperatureC": shot.get("developmentTemperature"), "DevelopmentTime": shot.get("developmentTime"),
        "RollRecord": record_url,
    }
    fields = {key: value for key, value in fields.items() if value not in (None, "")}
    if not (fields.get("Brand") and fields.get("Stock")):
        raise EditError(f"Films-Mgr roll {code} has no complete film stock record")
    tags = [
        "介质/胶片",
        "胶片/" + tag_component(fields["Brand"]) + "/" + tag_component(fields["Stock"]),
        "卷号/" + tag_component(fields["RollCode"]),
    ]
    for key, label in (("Format", "胶片规格"), ("Camera", "拍摄相机"), ("ExposureIndex", "EI")):
        if key in fields:
            tags.append(f"{label}/{tag_component(fields[key])}")
    return {
        "film": fields, "film_tags": tags, "scanPath": shot.get("scanPath"),
        "scanUrl": shot.get("scanUrl"), "status": shot.get("status"),
    }


def options(roll: dict, *, frame=None, scanned_on=None, scanner=None, replace_roll=False) -> dict:
    fields = dict(roll["film"])
    if frame is not None:
        fields["FrameNumber"] = xmp.text_value(frame)
    if scanned_on is not None:
        try:
            fields["ScannedOn"] = date.fromisoformat(scanned_on).isoformat()
        except ValueError as error:
            raise EditError("--scanned-on requires a YYYY-MM-DD date") from error
    if scanner is not None:
        fields["Scanner"] = xmp.text_value(scanner)
    return {"film": fields, "film_tags": roll["film_tags"], "replace_roll": replace_roll}


def images(paths: list[Path], *, allow_raw: bool) -> list[Path]:
    allowed = PHOTO_EXTENSIONS | RAW_EXTENSIONS if allow_raw else PHOTO_EXTENSIONS
    selected = [existing_file(path) for path in paths]
    for path in selected:
        if path.suffix.lower() not in allowed:
            raise EditError(f"Unsupported photo type: {path}")
    if len({path.resolve() for path in selected}) != len(selected):
        raise EditError("The same photo was supplied more than once")
    return selected


def tag(paths: list[Path], changes: dict, *, dry_run: bool) -> dict:
    plans = [xmp.prepare(path, **changes) for path in images(paths, allow_raw=True)]
    return {
        "dryRun": dry_run,
        "results": [
            {"sidecar": str(plan.path), "changed": None if dry_run else plan.apply()} for plan in plans
        ],
        "immichNext": "Run Sidecar Discover for new XMP files or Sidecar Sync for existing ones",
    }

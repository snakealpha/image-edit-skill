from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__, archive, film, immich, raster, xmp
from .api import films_client, immich_client
from .config import setting
from .storage import EditError, existing_file, mounted_root


def whole_number(minimum: int, maximum: int):
    def convert(value: str) -> int:
        number = int(value)
        if not minimum <= number <= maximum:
            raise argparse.ArgumentTypeError(f"expected {minimum}–{maximum}")
        return number
    return convert


def edit_flags(parser):
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--quality", type=whole_number(1, 95), default=76, help="JPEG quality (default 76)")
    parser.add_argument("--max-edge", type=whole_number(1, 100_000), help="resize without upscaling")
    parser.add_argument("--crop", nargs=4, type=int, metavar=("X", "Y", "WIDTH", "HEIGHT"), help="crop after applying image orientation")
    parser.add_argument("--png-colors", type=whole_number(2, 256), help="reduce PNG palette size")


def nas_flags(parser):
    parser.add_argument("--nas-root", type=Path, help="local mount for the NAS image archive")
    parser.add_argument("--dest-dir", metavar="FOLDER", help="verified folder under Images; relative or mapped absolute path")


def roll_flags(parser, *, required: bool):
    parser.add_argument("--roll", required=required, help="exact Films-Mgr roll code")
    parser.add_argument("--frame", help="explicit frame number for one image")
    parser.add_argument("--scanned-on", metavar="YYYY-MM-DD")
    parser.add_argument("--scanner")
    parser.add_argument("--replace-roll", action="store_true", help="correct a sidecar's previous roll assignment")
    parser.add_argument("--dry-run", action="store_true", help="validate and display targets without writing")


def selector_flags(parser):
    parser.add_argument("selector", help="photo URL, asset UUID, or stack UUID with --stack-id")
    parser.add_argument("--stack-id", action="store_true", help="selector is an Immich stack UUID")


def build_parser():
    parser = argparse.ArgumentParser(prog="image-edit", description="Photo editing, film XMP and Immich/NAS workflows")
    parser.add_argument("--version", action="version", version=__version__)
    subcommands = parser.add_subparsers(dest="command", required=True)

    compress = subcommands.add_parser("compress", help="crop or compress one JPEG or PNG into a new file")
    edit_flags(compress)
    compress.add_argument("--flatten", metavar="COLOR", help="required to export a transparent image as JPEG")
    compress.add_argument("--allow-larger", action="store_true", help="permit an output at least as large as the input")

    render = subcommands.add_parser("raw-render", help="render a positive RAW image as a JPEG or PNG")
    edit_flags(render)
    render.add_argument("--white-balance", choices=("camera", "auto"), default="camera")
    render.add_argument("--auto-bright", action="store_true")

    metadata = subcommands.add_parser("xmp", help="inspect or edit portable XMP sidecars")
    xmp_actions = metadata.add_subparsers(dest="action", required=True)
    show = xmp_actions.add_parser("show", help="read a photo's sidecar")
    show.add_argument("images", nargs="+", type=Path)
    set_xmp = xmp_actions.add_parser("set", help="write tags, description, rating or exact capture time")
    set_xmp.add_argument("images", nargs="+", type=Path)
    set_xmp.add_argument("--tag", action="append", default=[], help="repeatable tag; slash separates levels")
    set_xmp.add_argument("--description")
    set_xmp.add_argument("--rating", type=whole_number(0, 5))
    set_xmp.add_argument("--capture-time", metavar="ISO8601")
    set_xmp.add_argument("--dry-run", action="store_true")

    films = subcommands.add_parser("film", help="apply Films-Mgr roll metadata")
    film_actions = films.add_subparsers(dest="action", required=True)
    roll = film_actions.add_parser("roll", help="look up film, camera, development and scan folder")
    roll.add_argument("roll")
    film_tag = film_actions.add_parser("tag", help="apply one roll to selected images")
    film_tag.add_argument("images", nargs="+", type=Path)
    roll_flags(film_tag, required=True)
    film_publish = film_actions.add_parser("publish", help="archive tagged film derivatives")
    film_publish.add_argument("images", nargs="+", type=Path)
    roll_flags(film_publish, required=True)
    nas_flags(film_publish)

    library = subcommands.add_parser("immich", help="inspect a stack, fetch a RAW, or archive edits")
    library_actions = library.add_subparsers(dest="action", required=True)
    stack = library_actions.add_parser("stack", help="show exact RAW and derivative members")
    selector_flags(stack)
    fetch = library_actions.add_parser("fetch-raw", help="copy a RAW to a workstation and record its source stack")
    selector_flags(fetch)
    fetch.add_argument("--work-dir", type=Path, required=True)
    fetch.add_argument("--raw-id", help="choose a specific RAW when several are present")
    fetch.add_argument("--nas-root", type=Path, help="prefer a mounted original and copy its XMP too")
    fetch.add_argument("--immich-mount")

    returned = library_actions.add_parser("return", help="copy edited derivatives back to the correct NAS folder")
    returned.add_argument("images", nargs="+", type=Path)
    returned.add_argument("--work-dir", type=Path, required=True)
    nas_flags(returned)
    roll_flags(returned, required=False)
    restack = library_actions.add_parser("restack", help="join one indexed new derivative to its source stack")
    restack.add_argument("output_asset", help="photo URL or UUID of the indexed derivative")
    restack.add_argument("--work-dir", type=Path, required=True)
    restack.add_argument("--apply", action="store_true", help="write the stack change after reviewing the preview")
    return parser


def roll_and_changes(args):
    if args.frame is not None and len(args.images) != 1:
        raise EditError("--frame applies to one image at a time")
    if not args.roll:
        if args.replace_roll or any(value is not None for value in (args.frame, args.scanned_on, args.scanner)):
            raise EditError("Pass --roll to set film metadata")
        return None, None
    roll = film.lookup_roll(films_client(), args.roll)
    return roll, film.options(
        roll, frame=args.frame, scanned_on=args.scanned_on, scanner=args.scanner, replace_roll=args.replace_roll,
    )


def process(args):
    if args.command in {"compress", "raw-render"}:
        return raster.derivative(
            existing_file(args.input), args.output.expanduser(), raw=args.command == "raw-render",
            quality=args.quality, max_edge=args.max_edge, crop=args.crop, png_colors=args.png_colors,
            flatten=getattr(args, "flatten", None), allow_larger=getattr(args, "allow_larger", False),
            white_balance=getattr(args, "white_balance", "camera"), auto_bright=getattr(args, "auto_bright", False),
        )
    if args.command == "xmp":
        if args.action == "show":
            return [xmp.inspect(path) for path in film.images(args.images, allow_raw=True)]
        if not args.tag and args.description is None and args.rating is None and args.capture_time is None:
            raise EditError("Specify at least one XMP field to set")
        return film.tag(
            args.images, {"tags": args.tag, "description": args.description, "rating": args.rating,
                          "capture_time": args.capture_time}, dry_run=args.dry_run,
        )
    if args.command == "film":
        if args.action == "roll":
            return film.lookup_roll(films_client(), args.roll)
        roll, changes = roll_and_changes(args)
        if args.action == "tag":
            return film.tag(args.images, changes, dry_run=args.dry_run)
        root = mounted_root(args.nas_root)
        target = archive.select_folder(root, args.dest_dir, roll=roll)
        return archive.publish(args.images, root, target, changes=changes, dry_run=args.dry_run)
    if args.action == "return":
        roll, changes = roll_and_changes(args)
        return immich.return_edits(
            args.work_dir, args.images, mounted_root(args.nas_root),
            explicit=args.dest_dir, roll=roll, changes=changes, dry_run=args.dry_run,
        )
    client = immich_client()
    if args.action == "stack":
        return immich.inspect(client, args.selector, by_stack=args.stack_id)
    if args.action == "restack":
        return immich.restack(client, args.work_dir, args.output_asset, apply=args.apply)
    return immich.fetch(
        client, args.selector, args.work_dir, by_stack=args.stack_id, raw_id=args.raw_id,
        nas_root=mounted_root(args.nas_root) if args.nas_root or setting("IMAGE_EDIT_NAS_ROOT") else None,
        mount=args.immich_mount or setting("IMMICH_EXTERNAL_MOUNT", "/photos"),
    )


def main(argv=None) -> int:
    # Preserve non-ASCII paths in JSON when an agent redirects output on Windows.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    try:
        result = process(args)
    except (EditError, OSError, ValueError, KeyError, RuntimeError) as error:
        print(f"image-edit: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0

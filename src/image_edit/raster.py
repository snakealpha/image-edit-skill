from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageCms, ImageOps, PngImagePlugin

from . import xmp
from .storage import EditError, RAW_EXTENSIONS, install_new, staged_file, write_new

OUTPUT_FORMATS = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG"}
ORIENTATIONS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE, 8: Image.Transpose.ROTATE_90,
}


def geometry(image, crop, max_edge):
    if crop is not None:
        x, y, width, height = crop
        if min(x, y) < 0 or min(width, height) <= 0 or x + width > image.width or y + height > image.height:
            raise EditError(f"Crop is outside the oriented {image.width}×{image.height} image")
        image = image.crop((x, y, x + width, y + height))
    if max_edge is not None:
        image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    return image


def encode(image, destination, *, output_format, quality, png_colors, flatten):
    icc = image.info.get("icc_profile")
    exif = image.getexif()
    embedded_xmp = image.info.get("xmp") or image.info.get("XML:com.adobe.xmp")
    options = {}
    if exif:
        options["exif"] = exif.tobytes()
    if output_format == "JPEG":
        has_alpha = any(value.upper() == "A" for value in image.getbands()) or "transparency" in image.info
        if has_alpha:
            if flatten is None:
                raise EditError("JPEG cannot keep transparency; specify --flatten COLOR or choose PNG")
            rgba = image.convert("RGBA")
            canvas = Image.new("RGBA", rgba.size, flatten)
            canvas.alpha_composite(rgba)
            image = canvas.convert("RGB")
            if icc and ImageCms.getOpenProfile(BytesIO(icc)).profile.xcolor_space.strip() != "RGB":
                icc = None
        elif image.mode == "CMYK" and icc:
            profile = ImageCms.createProfile("sRGB")
            image = ImageCms.profileToProfile(image, BytesIO(icc), profile, outputMode="RGB")
            icc = ImageCms.ImageCmsProfile(profile).tobytes()
        elif image.mode not in ("RGB", "L", "CMYK"):
            image = image.convert("RGB")
        options.update(quality=quality, optimize=True, progressive=True)
        if embedded_xmp:
            options["xmp"] = embedded_xmp.encode("utf-8") if isinstance(embedded_xmp, str) else embedded_xmp
    else:
        if image.mode == "CMYK":
            if icc:
                profile = ImageCms.createProfile("sRGB")
                image = ImageCms.profileToProfile(image, BytesIO(icc), profile, outputMode="RGB")
                icc = ImageCms.ImageCmsProfile(profile).tobytes()
            else:
                image = image.convert("RGB")
        if png_colors is not None:
            mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
            if image.mode in ("1", "L", "LA", "I", "I;16"):
                icc = None
            image = image.convert(mode).quantize(colors=png_colors)
        options["optimize"] = True
        if embedded_xmp:
            png = PngImagePlugin.PngInfo()
            png.add_itxt("XML:com.adobe.xmp", embedded_xmp.decode("utf-8") if isinstance(embedded_xmp, bytes) else embedded_xmp)
            options["pnginfo"] = png
    if icc:
        options["icc_profile"] = icc
    image.save(destination, format=output_format, **options)


def derivative(
    source: Path, destination: Path, *, raw=False, quality=76, max_edge=None,
    crop=None, png_colors=None, flatten=None, allow_larger=False, white_balance="camera", auto_bright=False,
) -> dict:
    if source.resolve() == destination.resolve():
        raise EditError("Choose a new output filename")
    if destination.exists() or destination.is_symlink() or xmp.owned_path(destination):
        raise EditError(f"Output or its sidecar already exists: {destination}")
    output_format = OUTPUT_FORMATS.get(destination.suffix.lower())
    if output_format is None:
        raise EditError("Output must end in .jpg, .jpeg, or .png")
    if png_colors is not None and output_format != "PNG":
        raise EditError("--png-colors requires a PNG output")
    if flatten is not None and output_format != "JPEG":
        raise EditError("--flatten is only used for JPEG output")
    sidecar = xmp.existing_path(source)
    packet = xmp.Packet(sidecar.read_bytes()) if sidecar else None
    sidecar_orientation = xmp.first(packet, "tiff:Orientation") if packet else None
    if sidecar_orientation is not None and sidecar_orientation not in {str(value) for value in range(1, 9)}:
        raise EditError("Sidecar has an invalid TIFF orientation")
    companion = xmp.preferred_path(destination)
    sidecar_added = False
    with staged_file(destination) as temporary:
        if raw:
            if source.suffix.lower() not in RAW_EXTENSIONS:
                raise EditError(f"Input does not have a recognized RAW extension: {source}")
            try:
                import rawpy
            except ImportError as error:
                raise EditError('From the skill checkout, install the RAW extra with python -m pip install ".[raw]"') from error
            try:
                with source.open("rb") as file, rawpy.imread(file) as decoded:
                    pixels = decoded.postprocess(
                        use_camera_wb=white_balance == "camera", use_auto_wb=white_balance == "auto",
                        output_color=rawpy.ColorSpace.sRGB, output_bps=8, no_auto_bright=not auto_bright,
                    )
            except rawpy.LibRawError as error:
                raise EditError(f"LibRaw could not render {source}: {error}") from error
            image = geometry(Image.fromarray(pixels), crop, max_edge)
            encode(image, temporary, output_format=output_format, quality=quality, png_colors=png_colors, flatten=flatten)
        else:
            with Image.open(source) as opened:
                if opened.format not in {"JPEG", "PNG"} or getattr(opened, "is_animated", False):
                    raise EditError("Compression accepts a single-frame JPEG or PNG image")
                if sidecar_orientation is not None:
                    opened.getexif()[274] = int(sidecar_orientation)
                image = geometry(ImageOps.exif_transpose(opened), crop, max_edge)
                encode(image, temporary, output_format=output_format, quality=quality, png_colors=png_colors, flatten=flatten)
        old_size, new_size = source.stat().st_size, temporary.stat().st_size
        if not raw and not allow_larger and new_size >= old_size:
            raise EditError(
                f"Output would be {new_size} bytes, input is {old_size}; lower quality, reduce dimensions, "
                "use PNG palette quantization, or pass --allow-larger"
            )
        try:
            if packet is not None:
                if sidecar_orientation is not None and not raw:
                    packet.scalar("tiff:Orientation", "1")
                write_new(companion, packet.bytes())
                sidecar_added = True
            install_new(temporary, destination)
        except BaseException:
            if sidecar_added:
                companion.unlink(missing_ok=True)
            raise
    return {
        "output": str(destination), "bytes": new_size, "sourceBytes": old_size,
        "width": image.width, "height": image.height, "sidecar": str(companion) if sidecar_added else None,
    }

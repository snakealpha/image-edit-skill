from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from lxml import etree
from PIL import Image, IptcImagePlugin

from .storage import EditError, PHOTO_EXTENSIONS, replace_unchanged, write_new

NS = {
    "x": "adobe:ns:meta/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "xml": "http://www.w3.org/XML/1998/namespace",
    "dc": "http://purl.org/dc/elements/1.1/",
    "digiKam": "http://www.digikam.org/ns/1.0/",
    "lr": "http://ns.adobe.com/lightroom/1.0/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "exif": "http://ns.adobe.com/exif/1.0/",
    "tiff": "http://ns.adobe.com/tiff/1.0/",
    "film": "urn:films-mgr:xmp:film:1.0/",
}


def qname(name: str) -> str:
    prefix, field = name.split(":", 1)
    return f"{{{NS[prefix]}}}{field}"


def preferred_path(image: Path) -> Path:
    return image.with_name(f"{image.name}.xmp")


def owned_path(image: Path) -> Path | None:
    path = preferred_path(image)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise EditError(f"XMP path is not a regular file: {path}")
    return path if path.is_file() else None


def existing_path(image: Path) -> Path | None:
    if owned := owned_path(image):
        return owned
    legacy = image.with_suffix(".xmp")
    if legacy.is_symlink() or (legacy.exists() and not legacy.is_file()):
        raise EditError(f"XMP path is not a regular file: {legacy}")
    return legacy if legacy.is_file() else None


class Packet:
    def __init__(self, content: bytes | None = None):
        if content is None:
            root = etree.Element(qname("x:xmpmeta"), nsmap={key: val for key, val in NS.items() if key != "xml"})
            rdf = etree.SubElement(root, qname("rdf:RDF"))
            etree.SubElement(rdf, qname("rdf:Description"), attrib={qname("rdf:about"): ""})
            self.tree = etree.ElementTree(root)
        else:
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
            try:
                self.tree = etree.parse(io.BytesIO(content), parser)
            except etree.XMLSyntaxError as error:
                raise EditError(f"XMP is not valid XML: {error}") from error
            if self.tree.docinfo.doctype:
                raise EditError("XMP packets containing a DOCTYPE are unsupported")
        rdf = next(self.tree.iter(qname("rdf:RDF")), None)
        if rdf is None:
            raise EditError("XMP packet has no RDF container")
        self.descriptions = rdf.findall(qname("rdf:Description"))
        if not self.descriptions:
            raise EditError("XMP packet has no RDF Description")

    def values(self, name: str) -> list[str]:
        qualified = qname(name)
        values = []
        for node in self.descriptions:
            if qualified in node.attrib:
                values.append(node.attrib[qualified])
            for field in node.findall(qualified):
                items = field.findall(f"./*/{qname('rdf:li')}")
                if name == "dc:description":
                    items.sort(key=lambda item: item.get(qname("xml:lang")) != "x-default")
                values.extend(item.text for item in items if item.text)
                if not items and field.text and field.text.strip():
                    values.append(field.text)
        return list(dict.fromkeys(values))

    def replace(self, name: str):
        qualified = qname(name)
        destination = self.descriptions[0]
        for node in self.descriptions:
            if qualified in node.attrib or node.find(qualified) is not None:
                destination = node
                break
        for node in self.descriptions:
            node.attrib.pop(qualified, None)
            for field in node.findall(qualified):
                node.remove(field)
        return etree.SubElement(destination, qualified)

    def scalar(self, name: str, value: str | None) -> None:
        if value is None:
            qualified = qname(name)
            for node in self.descriptions:
                node.attrib.pop(qualified, None)
                for field in node.findall(qualified):
                    node.remove(field)
            return
        self.replace(name).text = value

    def bag(self, name: str, values: list[str]) -> None:
        sequence = etree.SubElement(self.replace(name), qname("rdf:Bag"))
        for value in values:
            etree.SubElement(sequence, qname("rdf:li")).text = value

    def description(self, text: str) -> None:
        qualified = qname("dc:description")
        translations = {}
        for node in self.descriptions:
            for field in node.findall(qualified):
                for child in field.findall(f"./*/{qname('rdf:li')}"):
                    language = child.get(qname("xml:lang"))
                    if language and language != "x-default" and child.text:
                        translations[language] = child.text
        alt = etree.SubElement(self.replace("dc:description"), qname("rdf:Alt"))
        for language, value in {"x-default": text, **translations}.items():
            etree.SubElement(alt, qname("rdf:li"), attrib={qname("xml:lang"): language}).text = value

    def bytes(self) -> bytes:
        return etree.tostring(self.tree, encoding="UTF-8", xml_declaration=True)


FILM_FIELDS = (
    "RollCode", "Brand", "Stock", "Format", "BoxSpeed", "ExposureIndex", "Camera",
    "CameraMake", "CameraModel", "FrameFormat", "ShotStartMonth", "ShotEndMonth",
    "DevelopedOn", "DeveloperRecipe", "DevelopmentTemperatureC", "DevelopmentTime",
    "FrameNumber", "ScannedOn", "Scanner", "RollRecord",
)
TAG_FIELDS = ("digiKam:TagsList", "lr:HierarchicalSubject", "dc:subject")


def embedded_tags(image: Path) -> list[str]:
    if image.suffix.lower() not in PHOTO_EXTENSIONS:
        return []
    with Image.open(image) as opened:
        embedded = opened.info.get("xmp") or opened.info.get("XML:com.adobe.xmp")
        if not embedded and opened.format == "TIFF":
            embedded = opened.tag_v2.get(700)
        iptc = IptcImagePlugin.getiptcinfo(opened) if opened.format in {"JPEG", "TIFF"} else None
        keywords = (iptc or {}).get((2, 25), [])
    if isinstance(keywords, bytes):
        keywords = [keywords]
    values = []
    for keyword in keywords:
        try:
            values.append(keyword.decode("utf-8"))
        except UnicodeDecodeError:
            values.append(keyword.decode("latin-1"))
    if not embedded:
        return values
    if isinstance(embedded, str):
        embedded = embedded.encode("utf-8")
    elif not isinstance(embedded, bytes):
        try:
            embedded = bytes(embedded)
        except (TypeError, ValueError) as error:
            raise EditError(f"Unrecognized embedded XMP in {image}") from error
    packet = Packet(embedded)
    values.extend(value for field in TAG_FIELDS for value in packet.values(field))
    return list(dict.fromkeys(values))


def first(packet: Packet, key: str) -> str | None:
    return next(iter(packet.values(key)), None)


def text_value(value: str) -> str:
    value = value.strip()
    if not value:
        raise EditError("Metadata values must not be empty")
    return value


def update(
    packet: Packet, *, tags=(), description=None, rating=None, capture_time=None,
    film=None, film_tags=(), replace_roll=False, embedded_tags=(),
) -> None:
    if description is not None:
        packet.description(description)
    if rating is not None:
        if not 0 <= rating <= 5:
            raise EditError("XMP rating must be between 0 and 5")
        packet.scalar("xmp:Rating", str(rating))
    if capture_time is not None:
        if "T" not in capture_time:
            raise EditError("Capture time must be an ISO 8601 date and time")
        try:
            parsed = datetime.fromisoformat(capture_time)
        except ValueError as error:
            raise EditError("Capture time must be an ISO 8601 date and time") from error
        packet.scalar("exif:DateTimeOriginal", parsed.isoformat())
        if packet.values("exif:SubSecDateTimeOriginal"):
            packet.scalar("exif:SubSecDateTimeOriginal", parsed.isoformat())
    if tags or film is not None:
        old_managed = set(packet.values("film:ManagedTags")) if film is not None else set()
        previous_tags = [value for key in TAG_FIELDS for value in packet.values(key)]
        hierarchy = [value.replace("|", "/") for value in (*previous_tags, *embedded_tags)]
        preserved = [value for value in hierarchy if value not in old_managed]
        new_tags = list(dict.fromkeys(preserved + [text_value(tag) for tag in tags] + list(film_tags)))
        packet.bag("digiKam:TagsList", new_tags)
        subject = [value for value in packet.values("dc:subject") if value not in old_managed]
        packet.bag("dc:subject", list(dict.fromkeys(subject + [text_value(tag) for tag in tags] + list(film_tags))))
    if film is None:
        return
    previous_roll = first(packet, "film:RollCode")
    same_roll = previous_roll and previous_roll.casefold() == film["RollCode"].casefold()
    if previous_roll and not same_roll and not replace_roll:
        raise EditError(f"XMP already belongs to roll {previous_roll}; use --replace-roll to correct it")
    for field in FILM_FIELDS:
        if field in {"FrameNumber", "ScannedOn", "Scanner"} and field not in film and same_roll:
            continue
        value = film.get(field)
        packet.scalar(f"film:{field}", str(value) if value not in (None, "") else None)
    packet.bag("film:ManagedTags", list(film_tags))


@dataclass
class Change:
    path: Path
    source: Path | None
    previous: bytes | None
    content: bytes

    def apply(self) -> bool:
        if self.source == self.path:
            if self.content == self.previous:
                return False
            replace_unchanged(self.path, self.previous, self.content)
        else:
            if self.source is not None and self.source.read_bytes() != self.previous:
                raise EditError(f"XMP changed during editing: {self.source}")
            write_new(self.path, self.content, shared=True)
        return True


def prepare(image: Path, **changes) -> Change:
    source = existing_path(image)
    previous = source.read_bytes() if source else None
    packet = Packet(previous)
    inherited = embedded_tags(image) if changes.get("tags") or changes.get("film") is not None else []
    update(packet, embedded_tags=inherited, **changes)
    return Change(preferred_path(image), source, previous, packet.bytes())


def inspect(image: Path) -> dict:
    source = existing_path(image)
    result = {"image": str(image), "sidecar": str(source) if source else None}
    if source is not None:
        packet = Packet(source.read_bytes())
        result.update(
            tags=packet.values("digiKam:TagsList") or packet.values("lr:HierarchicalSubject") or packet.values("dc:subject"),
            description=first(packet, "dc:description"),
            rating=first(packet, "xmp:Rating"),
            captureTime=first(packet, "exif:DateTimeOriginal"),
            film={field: value for field in FILM_FIELDS if (value := first(packet, f"film:{field}")) is not None},
        )
    return result

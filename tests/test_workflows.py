import json
import os
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from image_edit import archive, film, immich, raster, xmp
from image_edit.api import films_client, immich_client
from image_edit.config import setting
from image_edit.storage import EditError, nas_relative, under_root

RAW = "389767cd-29b5-4f14-b403-9b4ee7882001"
COVER = "389767cd-29b5-4f14-b403-9b4ee7882002"
OTHER = "389767cd-29b5-4f14-b403-9b4ee7882003"
OUTPUT = "389767cd-29b5-4f14-b403-9b4ee7882004"
STACK = "389767cd-29b5-4f14-b403-9b4ee7882005"
NEW_STACK = "389767cd-29b5-4f14-b403-9b4ee7882006"
RAW_BYTES = b"test raw bytes, returned by the fake Immich original endpoint"


def asset(identity, filename, path, stack=None):
    return {
        "id": identity, "originalFileName": filename, "originalPath": path, "libraryId": "external",
        "stack": {"id": stack} if stack else None,
    }


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def answer(self, content, *, code=200, content_type="application/json"):
        if isinstance(content, (dict, list)):
            content = json.dumps(content).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path.startswith("/api/v1/"):
            if self.headers.get("x-api-key"):
                self.answer({}, code=403)
            elif url.path == "/api/v1/shots" and parse_qs(url.query) == {"rollCode": ["2026-036"]}:
                self.answer([{
                    "rollCode": "2026-036", "variantId": 1, "cameraId": 2, "status": "developed",
                    "exposureIndex": 800, "shotStartMonth": "2026-10", "shotEndMonth": "2026-11",
                    "developedOn": "2026-11-25", "developmentRecipe": "XTOL 1+1",
                    "scanPath": r"\\archive-nas\media\photos\film-roll\2026-036",
                }])
            elif url.path == "/api/v1/variants/1":
                self.answer({"brand": "Ilford", "name": "HP5 Plus", "format": "135", "iso": 400})
            elif url.path == "/api/v1/cameras/2":
                self.answer({"name": "Nikon F3", "brand": "Nikon", "model": "F3", "frameFormat": "24×36"})
            else:
                self.answer({}, code=404)
        elif self.headers.get("x-api-key") != "test-key":
            self.answer({}, code=403)
        elif self.path == f"/api/assets/{RAW}/original":
            self.answer(RAW_BYTES, content_type="application/octet-stream")
        elif self.path.startswith("/api/assets/"):
            result = self.server.assets.get(self.path.rsplit("/", 1)[1])
            self.answer(result or {}, code=200 if result else 404)
        elif self.path in {f"/api/stacks/{STACK}", f"/api/stacks/{NEW_STACK}"}:
            self.answer(self.server.stack)
        else:
            self.answer({}, code=404)

    def do_POST(self):
        if self.path != "/api/stacks" or self.headers.get("x-api-key") != "test-key":
            self.answer({}, code=403)
            return
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if payload != {"assetIds": [COVER, OUTPUT]}:
            self.answer({}, code=400)
            return
        self.server.posts += 1
        for identity in (RAW, COVER, OTHER, OUTPUT):
            self.server.assets[identity]["stack"] = {"id": NEW_STACK}
        self.server.stack = {
            "id": NEW_STACK, "primaryAssetId": COVER,
            "assets": [self.server.assets[identity] for identity in (COVER, RAW, OTHER, OUTPUT)],
        }
        self.answer(self.server.stack, code=201)


class WorkflowsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.nas = self.root / "NAS"
        self.nas.mkdir()
        environment = patch.dict(os.environ, {
            "IMAGE_EDIT_CONFIG": str(self.root / "config.json"),
            "IMAGE_EDIT_NAS_UNC": r"\\archive-nas\media\photos",
            "IMAGE_EDIT_NAS_UNC_ALIASES": "",
            "IMAGE_EDIT_NAS_ROOT": "",
        })
        environment.start()
        self.addCleanup(environment.stop)

    def services(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        server.assets = {
            RAW: asset(RAW, "frame.NEF", "/photos/Raw/2026/frame.NEF", STACK),
            COVER: asset(COVER, "frame.jpg", "/photos/2026/成片/frame.jpg", STACK),
            OTHER: asset(OTHER, "other.png", "/photos/2026/成片/other.png", STACK),
            OUTPUT: asset(OUTPUT, "frame-edit.jpg", "/photos/2026/成片/frame-edit.jpg"),
        }
        server.stack = {"id": STACK, "primaryAssetId": COVER, "assets": [server.assets[i] for i in (COVER, RAW, OTHER)]}
        server.posts = 0
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        environment = patch.dict(os.environ, {"IMMICH_URL": url, "IMMICH_API_KEY": "test-key", "FILMS_MGR_URL": url})
        environment.start()
        self.addCleanup(environment.stop)
        return server, url

    def photo(self, path, *, mode="RGB"):
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new(mode, (60, 90), (23, 128, 220, 100) if mode == "RGBA" else (23, 128, 220)).save(path)
        return path

    def test_roll_metadata_preserves_original_and_legacy_sidecar(self):
        self.services()
        scan = self.photo(self.root / "帧01.jpg")
        before = scan.read_bytes()
        legacy = scan.with_suffix(".xmp")
        legacy_content = b"""<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
          xmlns:lr="http://ns.adobe.com/lightroom/1.0/" xmlns:other="urn:test">
          <rdf:Description other:example="preserve"><lr:HierarchicalSubject><rdf:Bag><rdf:li>Places|Shanghai</rdf:li>
          </rdf:Bag></lr:HierarchicalSubject></rdf:Description></rdf:RDF>"""
        legacy.write_bytes(legacy_content)
        roll = film.lookup_roll(films_client(), "2026-036")
        settings = film.options(roll, frame="01", scanned_on="2026-12-01")
        film.tag([scan], settings, dry_run=True)
        self.assertFalse(xmp.preferred_path(scan).exists())
        film.tag([scan], settings, dry_run=False)
        result = xmp.inspect(scan)
        self.assertEqual(result["film"]["FrameNumber"], "01")
        self.assertEqual(result["film"]["BoxSpeed"], "400")
        self.assertEqual(result["film"]["ExposureIndex"], "800")
        self.assertEqual(result["film"]["ShotStartMonth"], "2026-10")
        self.assertEqual(result["film"]["ScannedOn"], "2026-12-01")
        self.assertIsNone(result["captureTime"])
        self.assertIn("Places/Shanghai", result["tags"])
        self.assertIn("卷号/2026-036", result["tags"])
        self.assertIn(b'other:example="preserve"', xmp.preferred_path(scan).read_bytes())
        self.assertEqual(legacy.read_bytes(), legacy_content)
        self.assertEqual(scan.read_bytes(), before)

    def test_publish_is_idempotent_and_rejects_different_files(self):
        self.services()
        roll = film.lookup_roll(films_client(), "2026-036")
        folder = self.nas / "film-roll" / "2026-036"
        folder.mkdir(parents=True)
        relative = archive.select_folder(self.nas, None, roll=roll)
        edit = self.photo(self.root / "001.jpg")
        preview = archive.publish([edit], self.nas, relative, changes=film.options(roll), dry_run=True)
        final = Path(preview["files"][0]["path"])
        self.assertFalse(final.exists())
        archive.publish([edit], self.nas, relative, changes=film.options(roll), dry_run=False)
        archive.publish([edit], self.nas, relative, changes=film.options(roll), dry_run=False)
        self.assertEqual(final.read_bytes(), edit.read_bytes())
        self.assertIn("胶片/Ilford/HP5 Plus", xmp.inspect(final)["tags"])
        edit.write_bytes(b"different")
        with self.assertRaisesRegex(EditError, "Different file"):
            archive.publish([edit], self.nas, relative, changes=None, dry_run=False)

    def test_publish_does_not_replace_shared_legacy_sidecar(self):
        self.services()
        folder = self.nas / "film-roll"
        folder.mkdir()
        (folder / "01.NEF").write_bytes(RAW_BYTES)
        packet = xmp.Packet()
        xmp.update(packet, tags=["old"])
        legacy = folder / "01.xmp"
        legacy.write_bytes(packet.bytes())
        source = self.photo(self.root / "01.jpg")
        roll = film.lookup_roll(films_client(), "2026-036")
        result = archive.publish([source], self.nas, "film-roll", changes=film.options(roll), dry_run=False)
        self.assertEqual(legacy.read_bytes(), packet.bytes())
        self.assertEqual(Path(result["files"][0]["sidecar"]).name, "01.jpg.xmp")
        self.assertIn("old", xmp.inspect(folder / "01.jpg")["tags"])
        self.assertIn("卷号/2026-036", xmp.inspect(folder / "01.jpg")["tags"])

    def test_immich_round_trip_keeps_old_primary_and_other_members(self):
        server, url = self.services()
        self.photo(self.nas / "2026" / "成片" / "frame.jpg")
        work = self.root / "working"
        client = immich_client()
        result = immich.fetch(
            client, f"{url}/photos/{COVER}", work, by_stack=False, raw_id=None, nas_root=None, mount="/photos",
        )
        self.assertEqual(Path(result["raw"]).read_bytes(), RAW_BYTES)
        edit = self.photo(work / "frame-edit.jpg")
        result = immich.return_edits(work, [edit], self.nas)
        self.assertEqual(result["files"][0]["relativePath"], "2026/成片/frame-edit.jpg")
        self.assertEqual(immich.restack(client, work, OUTPUT, apply=False)["memberCount"], 4)
        self.assertEqual(server.posts, 0)
        self.assertEqual(immich.restack(client, work, OUTPUT, apply=True)["stackId"], NEW_STACK)
        self.assertEqual(immich.restack(client, work, OUTPUT, apply=True)["status"], "already-stacked")
        self.assertEqual(server.posts, 1)

    def test_compression_smaller_and_preserves_orientation_and_xmp(self):
        source = self.root / "large.jpeg"
        exif = Image.Exif()
        exif[274] = 6
        exif[271] = "Nikon"
        Image.effect_noise((250, 160), 58).convert("RGB").save(source, quality=100, exif=exif)
        xmp.prepare(source, tags=["地点/上海"], rating=3).apply()
        output = self.root / "small.jpg"
        result = raster.derivative(source, output, quality=62, max_edge=100, crop=(5, 5, 150, 230))
        self.assertLess(result["bytes"], result["sourceBytes"])
        with Image.open(output) as image:
            self.assertEqual(image.size, (65, 100))
            self.assertIsNone(image.getexif().get(274))
            self.assertEqual(image.getexif()[271], "Nikon")
        self.assertIn("地点/上海", xmp.inspect(output)["tags"])

    def test_png_requires_background_for_jpeg_and_allows_palette(self):
        source = self.photo(self.root / "alpha.png", mode="RGBA")
        jpeg = self.root / "alpha.jpg"
        with self.assertRaisesRegex(EditError, "transparency"):
            raster.derivative(source, jpeg, allow_larger=True)
        self.assertFalse(jpeg.exists())
        result = raster.derivative(source, self.root / "palette.png", png_colors=16, allow_larger=True)
        with Image.open(result["output"]) as output:
            self.assertEqual(output.mode, "P")
            self.assertEqual(output.convert("RGBA").getpixel((0, 0))[3], 100)

    def test_derivative_normalizes_applied_sidecar_orientation(self):
        source = self.photo(self.root / "original.jpg")
        packet = xmp.Packet()
        packet.scalar("tiff:Orientation", "6")
        xmp.preferred_path(source).write_bytes(packet.bytes())
        result = raster.derivative(source, self.root / "turned.jpg", allow_larger=True)
        replacement = xmp.Packet(Path(result["sidecar"]).read_bytes())
        self.assertEqual((result["width"], result["height"]), (90, 60))
        self.assertEqual(xmp.first(replacement, "tiff:Orientation"), "1")
        self.assertEqual(xmp.preferred_path(source).read_bytes(), packet.bytes())

    def test_archive_boundaries_and_missing_destination(self):
        self.assertEqual(nas_relative(r"\\archive-nas\media\photos\film-roll\2026-036"), "film-roll/2026-036")
        self.assertEqual(nas_relative("smb://archive-nas/media/photos/film-roll/%E7%89%87"), "film-roll/片")
        with self.assertRaises(EditError):
            nas_relative(r"\\archive-nas\media\other")
        with self.assertRaises(EditError):
            under_root(self.nas, "film-roll/../../outside")
        with self.assertRaisesRegex(EditError, "No verified output folder"):
            archive.select_folder(self.nas, None, roll={})

    def test_local_services_bypass_system_proxy(self):
        self.services()
        settings = {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}
        with patch.dict(os.environ, settings):
            self.assertEqual(film.lookup_roll(films_client(), "2026-036")["film"]["Stock"], "HP5 Plus")

    def test_local_configuration_and_environment_precedence(self):
        profile = self.root / "config.json"
        profile.write_text(json.dumps({"IMMICH_URL": "http://gallery.example"}), encoding="utf-8")
        with patch.dict(os.environ, {"IMMICH_URL": ""}):
            self.assertEqual(setting("IMMICH_URL"), "http://gallery.example")
        with patch.dict(os.environ, {"IMMICH_URL": "http://localhost:2283"}):
            self.assertEqual(setting("IMMICH_URL"), "http://localhost:2283")


if __name__ == "__main__":
    unittest.main()

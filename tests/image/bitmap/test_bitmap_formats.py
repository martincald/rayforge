import io

import pytest
from PIL import Image

from swiftcut.core.vectorization_spec import TraceSpec
from swiftcut.image import import_file_from_bytes
from swiftcut.image.base_importer import ImporterFeature
from swiftcut.image.registry import importer_registry, renderer_registry

MM_PER_INCH = 25.4
FORMATS = [
    ("GIF", ".gif", "image/gif", "GifImporter"),
    ("TIFF", ".tiff", "image/tiff", "TiffImporter"),
    ("TIFF", ".tif", "image/tiff", "TiffImporter"),
    ("WEBP", ".webp", "image/webp", "WebpImporter"),
]


def _picture(size=(40, 20), color=(0, 0, 0)) -> Image.Image:
    """A white image with a filled black box, so tracing finds a shape."""
    img = Image.new("RGB", size, (255, 255, 255))
    img.paste(color, (5, 5, size[0] - 5, size[1] - 5))
    return img


def _encode(fmt: str, img: Image.Image, **kwargs) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format=fmt, **kwargs)
    return buf.getvalue()


def _import(data: bytes, name: str, mime: str):
    payload = import_file_from_bytes(data, name, mime, TraceSpec())
    assert payload is not None and payload.items
    return payload


@pytest.mark.parametrize("fmt, ext, mime, cls_name", FORMATS)
def test_registry_resolves_extension_and_mime(fmt, ext, mime, cls_name):
    by_ext = importer_registry.get_by_extension(ext)
    by_mime = importer_registry.get_by_mime_type(mime)
    assert by_ext is not None and by_ext.__name__ == cls_name
    assert by_mime is by_ext
    assert ImporterFeature.BITMAP_TRACING in by_ext.features
    assert mime in importer_registry.mime_types_by_feature(
        ImporterFeature.BITMAP_TRACING
    )
    assert ext in importer_registry.get_supported_extensions()


def test_file_chooser_filters_list_the_new_extensions():
    filters = {f.label: f for f in importer_registry.get_all_filters()}
    assert ".gif" in filters["GIF files"].extensions
    assert {".tif", ".tiff"} <= set(filters["TIFF files"].extensions)
    assert ".webp" in filters["WebP files"].extensions
    assert "image/webp" in filters["WebP files"].mime_types


@pytest.mark.parametrize("fmt, ext, mime, cls_name", FORMATS[:1] + FORMATS[3:])
def test_import_without_resolution_uses_96_dpi(fmt, ext, mime, cls_name):
    data = _encode(fmt, _picture())
    source = _import(data, f"pic{ext}", mime).source
    assert (source.width_px, source.height_px) == (40, 20)
    assert source.width_mm == pytest.approx(40 * MM_PER_INCH / 96)
    assert source.height_mm == pytest.approx(20 * MM_PER_INCH / 96)
    assert type(source.renderer).__name__ == "BitmapRenderer"
    assert renderer_registry.get(source.renderer.__class__.__name__)


def test_tiff_with_dpi_keeps_real_size():
    data = _encode("TIFF", _picture((300, 150)), dpi=(300, 300))
    source = _import(data, "scan.tif", "image/tiff").source
    assert source.width_mm == pytest.approx(300 * MM_PER_INCH / 300, rel=1e-3)
    assert source.height_mm == pytest.approx(150 * MM_PER_INCH / 300, rel=1e-3)


def test_scan_reports_natural_size():
    data = _encode("TIFF", _picture((300, 150)), dpi=(300, 300))
    cls = importer_registry.get_by_extension(".tiff")
    manifest = cls(data).scan()
    assert manifest.natural_size_mm == pytest.approx((25.4, 12.7), rel=1e-3)


def test_animated_gif_imports_first_frame_only():
    first = _picture((40, 20))
    second = Image.new("RGB", (40, 20), (255, 255, 255))
    data = _encode("GIF", first, save_all=True, append_images=[second])
    payload = _import(data, "anim.gif", "image/gif")
    assert len(payload.items) == 1
    assert payload.source.width_px == 40


def test_multipage_tiff_imports_first_page_only():
    first = _picture((40, 20))
    second = Image.new("RGB", (80, 60), (255, 255, 255))
    data = _encode("TIFF", first, save_all=True, append_images=[second])
    source = _import(data, "pages.tiff", "image/tiff").source
    assert (source.width_px, source.height_px) == (40, 20)


def test_traces_the_shape_into_geometry():
    data = _encode("WEBP", _picture(), lossless=True)
    payload = _import(data, "pic.webp", "image/webp")
    wp = payload.items[0]
    assert wp.size[0] > 0 and wp.size[1] > 0


def test_invalid_data_returns_no_items():
    cls = importer_registry.get_by_extension(".gif")
    importer = cls(b"not an image")
    assert importer.scan().errors
    assert importer.parse() is None

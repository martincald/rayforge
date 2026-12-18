"""
Adobe Illustrator and EPS files.

An .ai file saved with "Create PDF Compatible File" (Illustrator's
default since version 9) is a PDF inside, and goes to the PDF importer
as it is. Anything else (PostScript-only .ai files, EPS, PS) needs
Ghostscript, which SwiftCut does not ship (AGPL), so those fail with
one message that says what to do instead.

Upstream Rayforge converts them with Ghostscript; see
docs/upstream-port-assessment.md rows 1 and 2.
"""

import logging
from gettext import gettext as _
from pathlib import Path
from typing import ClassVar

try:
    import pymupdf
except ImportError:
    import fitz as pymupdf

from ...core.source_asset import SourceAsset
from ...core.vectorization_spec import VectorizationSpec
from ..base_importer import ImporterFeature
from ..import_tree import ImportTree
from ..pdf.importer import PdfImporter
from ..pdf.pdf_vector import PdfVectorImporter
from ..structures import ImportManifest, ImportResult

logger = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"
# PDF allows junk before the header; Illustrator sometimes writes some.
PDF_HEADER_WINDOW = 1024


def is_pdf(data: bytes) -> bool:
    """True if the data has a PDF header near its start."""
    return PDF_MAGIC in data[:PDF_HEADER_WINDOW]


class AiImporter(PdfImporter):
    """
    Illustrator files that are PDFs inside. The layers (optional
    content groups) come in as source layers.
    """

    label = "Adobe Illustrator files"
    mime_types = (
        "application/illustrator",
        "application/vnd.adobe.illustrator",
    )
    extensions = (".ai",)
    features: ClassVar[set[ImporterFeature]] = {
        ImporterFeature.DIRECT_VECTOR,
        ImporterFeature.LAYER_SELECTION,
    }

    def __init__(self, data: bytes, source_file: Path | None = None):
        super().__init__(data, source_file)
        self._failed = not is_pdf(data)
        if self._failed:
            logger.warning(
                f"{self.source_file.name} has no PDF header "
                f"(starts with {data[:12]!r})"
            )

    @staticmethod
    def message() -> str:
        return _(
            "This Illustrator file cannot be opened. In Illustrator, "
            'save it again with "Create PDF Compatible File" ticked, or '
            "use File > Export > Export As > SVG."
        )

    def _fail(self, reason: str | None = None) -> None:
        if reason:
            logger.warning(f"{self.source_file.name}: {reason}")
        self._errors[:] = [self.message()]

    def scan(self) -> ImportManifest:
        if self._failed:
            self._fail()
            return ImportManifest(
                title=self.source_file.name, errors=self._errors
            )
        manifest = super().scan()
        if manifest.errors:
            self._fail("; ".join(manifest.errors))
            manifest.errors = self._errors
        return manifest

    def get_doc_items(
        self, vectorization_spec: VectorizationSpec | None = None
    ) -> ImportResult | None:
        if self._failed:
            self._fail()
            return ImportResult(
                payload=None,
                parse_result=None,
                warnings=self._warnings,
                errors=self._errors,
            )
        result = super().get_doc_items(vectorization_spec)
        if result is not None and result.payload is None and result.errors:
            self._fail("; ".join(result.errors))
            result.errors[:] = self._errors
        return result

    def get_doc_items_for_reimport(
        self,
        existing_source_asset: SourceAsset,
        vectorization_spec: VectorizationSpec,
    ) -> ImportResult | None:
        if self._failed:
            return self.get_doc_items(vectorization_spec)
        return super().get_doc_items_for_reimport(
            existing_source_asset, vectorization_spec
        )

    def build_tree(self, ppi: float | None = None) -> ImportTree | None:
        if self._failed:
            return None
        try:
            return PdfVectorImporter(
                self.raw_data, self.source_file
            ).build_tree(ppi)
        except (pymupdf.FileDataError, ValueError, RuntimeError) as e:
            self._fail(f"could not read the structure: {e}")
            return None


class EpsImporter(AiImporter):
    """
    EPS and PostScript files: listed so that dropping one explains
    why it cannot be opened, instead of being ignored.
    """

    label = "EPS and PostScript files (cannot be opened)"
    mime_types = (
        "image/x-eps",
        "application/postscript",
        "application/eps",
        "image/eps",
    )
    extensions = (".eps", ".epsf", ".ps")

    def __init__(self, data: bytes, source_file: Path | None = None):
        super().__init__(data, source_file)
        self._failed = True

    @staticmethod
    def message() -> str:
        return _(
            "EPS files cannot be opened. In your drawing program, export "
            "the drawing as SVG or PDF and import that."
        )

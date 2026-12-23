"""Extract text and tables from PDF, DOCX, and PPTX files into JSON."""

from __future__ import annotations

import argparse
from functools import lru_cache
from io import BytesIO
import json
import logging
import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image


_BULLET_PREFIX = re.compile(
    r"^(?:[•●▪‣◦*§\uF0A7]|\uFFFD)\s*|^(?:[-–—]\s+|\d+[.)]\s+)"
)
_TABLE_CELL_SEPARATOR = re.compile(r"\s{2,}")
_LOGGER = logging.getLogger(__name__)
_IMAGE_EXTENSIONS = {
    ".bmp",
    ".gif",
    ".jpeg",
    ".jpg",
    ".png",
    ".tif",
    ".tiff",
    ".webp",
}


def _table_row(line: str) -> tuple[list[str], list[int]] | None:
    """Utility: Identify a row that contains separated table cells.

    Input: A line of extracted text.
    Output: The cell strings and separator positions, or None."""
    separators = [match.start() for match in _TABLE_CELL_SEPARATOR.finditer(line)]
    cells = [cell.strip() for cell in _TABLE_CELL_SEPARATOR.split(line.strip())]
    if len(cells) < 2 or any(not cell for cell in cells):
        return None
    return cells, separators


@lru_cache(maxsize=1)
def _get_ocr_engine() -> Any:
    """Utility: Create and cache the local OCR engine.

    Input: None.
    Output: The cached RapidOCR engine."""
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise RuntimeError(
            "Image OCR requires rapidocr-onnxruntime. Install dependencies with: "
            "pip install -r requirements.txt"
        ) from exc
    return RapidOCR()


def _looks_like_chart(image: Image.Image) -> bool:
    """Utility: Heuristically detect chart-like axes in an image.

    Input: A PIL image.
    Output: True when both horizontal and vertical axes are detected."""
    grayscale = image.convert("L")
    grayscale.thumbnail((512, 512))
    width, height = grayscale.size
    if width < 100 or height < 100:
        return False

    pixels = np.asarray(grayscale)
    dark_pixels = pixels < 110
    horizontal_axes = [
        row
        for row in range(int(height * 0.15), int(height * 0.9))
        if np.count_nonzero(dark_pixels[row]) >= width * 0.4
    ]
    vertical_axes = [
        column
        for column in range(int(width * 0.1), int(width * 0.9))
        if np.count_nonzero(dark_pixels[:, column]) >= height * 0.4
    ]
    return bool(horizontal_axes and vertical_axes)


def _image_node(
    image_data: bytes,
    name: str,
    source: str | None = None,
) -> dict[str, Any]:
    """Utility: Build a JSON image block and attach OCR/chart metadata.

    Input: Image bytes, display name, and optional source label.
    Output: A JSON-serializable image block."""
    with Image.open(BytesIO(image_data)) as source_image:
        image = source_image.convert("RGB")
        image_format = source_image.format
        width, height = source_image.size
        detections, _ = _get_ocr_engine()(np.asarray(image))

    recognized_text: list[dict[str, Any]] = []
    if detections:
        for detection in detections:
            text = detection[1].strip()
            if text:
                recognized_text.append(
                    {"type": "text", "text": text, "confidence": float(detection[2])}
                )

    children: list[dict[str, Any]] = list(recognized_text)
    if _looks_like_chart(image):
        children.append(
            {
                "type": "chart",
                "classification": "heuristic",
                "labels": [item["text"] for item in recognized_text],
            }
        )

    node: dict[str, Any] = {
        "type": "image",
        "name": name,
        "format": image_format.lower() if image_format else None,
        "width": width,
        "height": height,
        "children": children,
    }
    if source:
        node["source"] = source
    return node


def _pdf_page_blocks(text: str, layout_text: str) -> list[dict[str, Any]]:
    """Utility: Classify extracted PDF text into readable blocks.

    Input: Plain and layout-preserving text for one page.
    Output: A list of typed paragraph, heading, bullet, or table blocks."""
    layout_lines = layout_text.splitlines()
    heading_lines: set[int] = set()
    first_line_index = next(
        (line_index for line_index, line in enumerate(layout_lines) if line.strip()),
        None,
    )
    if first_line_index is not None:
        first_line = layout_lines[first_line_index]
        first_text = first_line.strip()
        indentation = len(first_line) - len(first_line.lstrip())
        if (
            indentation >= 2
            and len(first_text) <= 120
            and not first_text.endswith((".", "?", "!", ":", ";"))
            and not _BULLET_PREFIX.match(first_text)
        ):
            heading_lines.add(first_line_index)
            for line_index in range(first_line_index + 1, len(layout_lines)):
                line = layout_lines[line_index]
                candidate = line.strip()
                if not candidate:
                    break
                candidate_indentation = len(line) - len(line.lstrip())
                if (
                    candidate_indentation >= 2
                    and len(candidate) <= 100
                    and not candidate.endswith((".", "?", "!", ":", ";"))
                    and not _BULLET_PREFIX.match(candidate)
                ):
                    heading_lines.add(line_index)
                else:
                    break
    heading_text = " ".join(
        layout_lines[line_index].strip() for line_index in sorted(heading_lines)
    )
    heading_start = min(heading_lines, default=-1)

    table_rows: dict[int, tuple[list[str], bool]] = {}
    index = 0
    while index < len(layout_lines):
        first = layout_lines[index].strip()
        if not first or _BULLET_PREFIX.match(first):
            index += 1
            continue
        candidate = _table_row(layout_lines[index])
        if candidate is None:
            index += 1
            continue

        cells, separator_positions = candidate
        run = [(index, cells)]
        next_index = index + 1
        while next_index < len(layout_lines):
            next_line = layout_lines[next_index]
            next_candidate = _table_row(next_line)
            if (
                not next_line.strip()
                or _BULLET_PREFIX.match(next_line.strip())
                or next_candidate is None
                or len(next_candidate[0]) != len(cells)
                or len(next_candidate[1]) != len(separator_positions)
                or any(
                    abs(current - expected) > 2
                    for current, expected in zip(
                        next_candidate[1], separator_positions
                    )
                )
            ):
                break
            run.append((next_index, next_candidate[0]))
            next_index += 1

        if len(run) >= 2:
            for row_offset, (row_index, row_cells) in enumerate(run):
                table_rows[row_index] = (row_cells, row_offset == 0)
            index = next_index
        else:
            index += 1

    blocks: list[dict[str, Any]] = []
    paragraph_lines: list[str] = []
    first_block = not heading_lines

    def flush_paragraph() -> None:
        """Utility: Append the accumulated paragraph to the page block list.

        Input: None; uses the current paragraph buffer.
        Output: None; mutates the page block list and clears the buffer."""
        nonlocal first_block
        if not paragraph_lines:
            return
        paragraph = " ".join(line.strip() for line in paragraph_lines).strip()
        paragraph_lines.clear()
        if not paragraph:
            return

        is_heading = (
            first_block
            and len(paragraph) <= 120
            and not paragraph.endswith((".", "?", "!", ":", ";"))
        )
        blocks.append(
            {
                "type": "heading" if is_heading else "paragraph",
                "text": paragraph,
            }
        )
        first_block = False

    consumed_table_rows: set[int] = set()
    for line_index, line in enumerate(layout_lines):
        if line_index in heading_lines:
            flush_paragraph()
            if line_index == heading_start:
                blocks.append({"type": "heading", "text": heading_text})
                first_block = False
            continue
        if line_index in consumed_table_rows:
            continue
        if line_index in table_rows:
            flush_paragraph()
            table_content = []
            row_index = line_index
            first_row_cells = table_rows[row_index][0]
            has_header = any(
                character.isalpha()
                for cell in first_row_cells
                for character in cell
            )
            while row_index in table_rows:
                cells, is_header = table_rows[row_index]
                table_content.append(
                    {
                        "type": (
                            "table_header"
                            if is_header and has_header
                            else "table_data"
                        ),
                        "cells": cells,
                    }
                )
                consumed_table_rows.add(row_index)
                row_index += 1
            blocks.append({"type": "table", "rows": table_content})
            first_block = False
            continue

        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            continue

        bullet = _BULLET_PREFIX.match(stripped)
        if bullet is None:
            embedded_bullet = stripped.find("\uF0A7")
            if embedded_bullet > 0:
                flush_paragraph()
                preceding_text = stripped[:embedded_bullet].strip()
                if preceding_text:
                    blocks.append({"type": "paragraph", "text": preceding_text})
                    first_block = False
                stripped = stripped[embedded_bullet:]
                bullet = _BULLET_PREFIX.match(stripped)
        if bullet:
            flush_paragraph()
            item_text = stripped[bullet.end():].strip()
            if item_text:
                blocks.append({"type": "bullet_point", "text": item_text})
                first_block = False
            continue

        paragraph_lines.append(stripped)

    flush_paragraph()
    if not blocks and text.strip():
        blocks.append({"type": "paragraph", "text": text.strip()})
    return blocks


def extract_pdf(path: Path) -> dict[str, Any]:
    """Utility: Extract text, layout blocks, metadata, and images from a PDF.

    Input: A PDF path.
    Output: The extracted document mapping."""
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError(
            "PDF support requires pypdf. Install dependencies with: "
            "pip install -r requirements.txt"
        ) from exc

    reader = PdfReader(path)
    pages = []
    for number, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        layout_text = page.extract_text(extraction_mode="layout") or text
        pages.append(
            {
                "type": "page",
                "number": number,
                "text": text,
                "blocks": _pdf_page_blocks(text, layout_text),
            }
        )
        for image in page.images:
            pages[-1]["blocks"].append(
                _image_node(
                    image.data,
                    image.name,
                    source=f"page:{number}",
                )
            )
    return {
        "source": path.name,
        "format": "pdf",
        "metadata": {
            "title": reader.metadata.title if reader.metadata else None,
            "author": reader.metadata.author if reader.metadata else None,
        },
        "content": pages,
    }


def extract_pptx(path: Path) -> dict[str, Any]:
    """Utility: Extract text, tables, and images from a PowerPoint file.

    Input: A PPTX path.
    Output: The extracted document mapping."""
    try:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
    except ImportError as exc:
        raise RuntimeError(
            "PowerPoint support requires python-pptx. Install dependencies with: "
            "pip install -r requirements.txt"
        ) from exc

    presentation = Presentation(str(path))
    slides: list[dict[str, Any]] = []
    for slide_number, slide in enumerate(presentation.slides, start=1):
        blocks: list[dict[str, Any]] = []
        for shape in slide.shapes:
            if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                try:
                    image_data = shape.image.blob
                except ValueError as exc:
                    if str(exc) != "no embedded image":
                        raise
                    _LOGGER.warning(
                        "Skipping linked PowerPoint image '%s' on slide %s; "
                        "the image is not embedded in the presentation.",
                        shape.name,
                        slide_number,
                    )
                    blocks.append(
                        {
                            "type": "image",
                            "name": shape.name,
                            "source": f"slide:{slide_number}",
                            "embedded": False,
                            "children": [],
                        }
                    )
                    continue
                blocks.append(
                    _image_node(
                        image_data,
                        shape.name,
                        source=f"slide:{slide_number}",
                    )
                )
                continue
            if shape.has_text_frame:
                text = "\n".join(
                    paragraph.text for paragraph in shape.text_frame.paragraphs
                ).strip()
                if text:
                    blocks.append({"type": "text", "text": text, "shape": shape.name})
            if shape.has_table:
                blocks.append(
                    {
                        "type": "table",
                        "rows": [
                            [cell.text for cell in row.cells]
                            for row in shape.table.rows
                        ],
                    }
                )
        slides.append({"type": "slide", "number": slide_number, "blocks": blocks})

    return {
        "source": path.name,
        "format": "pptx",
        "metadata": {"title": presentation.core_properties.title or None},
        "content": slides,
    }


def extract_docx(path: Path) -> dict[str, Any]:
    """Utility: Extract paragraphs, tables, and images from a Word file.

    Input: A DOCX path.
    Output: The extracted document mapping."""
    try:
        from docx import Document
        from docx.oxml.ns import qn
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise RuntimeError(
            "Word support requires python-docx. Install dependencies with: "
            "pip install -r requirements.txt"
        ) from exc

    document = Document(path)
    blocks: list[dict[str, Any]] = []
    body = document.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            paragraph = Paragraph(child, document)
            if paragraph.text.strip():
                blocks.append(
                    {
                        "type": "paragraph",
                        "text": paragraph.text,
                        "style": paragraph.style.name,
                    }
                )
        elif child.tag == qn("w:tbl"):
            table = Table(child, document)
            blocks.append(
                {
                    "type": "table",
                    "rows": [
                        [
                            "\n".join(
                                Paragraph(paragraph, document).text
                                for paragraph in cell.iter(qn("w:p"))
                            )
                            for cell in row._tr.tc_lst
                        ]
                        for row in table.rows
                    ],
                }
            )

    for image_number, inline_shape in enumerate(document.inline_shapes, start=1):
        for blip in inline_shape._inline.xpath(".//a:blip"):
            relationship_id = blip.get(qn("r:embed"))
            image_part = document.part.related_parts[relationship_id]
            image_name = Path(str(image_part.partname)).name
            blocks.append(
                _image_node(
                    image_part.blob,
                    image_name or f"image-{image_number}",
                    source="document",
                )
            )

    properties = document.core_properties
    return {
        "source": path.name,
        "format": "docx",
        "metadata": {
            "title": properties.title or None,
            "author": properties.author or None,
        },
        "content": blocks,
    }


def extract_txt(path: Path) -> dict[str, Any]:
    """Utility: Read UTF-8 text into numbered paragraph entries.

    Input: A text file path.
    Output: The extracted document mapping."""
    text = path.read_text(encoding="utf-8-sig")
    paragraphs = [
        line.strip()
        for line in text.splitlines()
        if line.strip()
    ]
    return {
        "source": path.name,
        "format": "txt",
        "metadata": {},
        "content": [
            {"type": "paragraph", "text": paragraph}
            for paragraph in paragraphs
        ],
    }


def extract_document(path: Path) -> dict[str, Any]:
    """Utility: Dispatch a supported file to its format-specific extractor.

    Input: A supported document or image path.
    Output: The extracted document mapping; unsupported files raise ValueError."""
    if not path.is_file():
        raise FileNotFoundError(f"Input file does not exist: {path}")

    extractors = {
        ".pdf": extract_pdf,
        ".pptx": extract_pptx,
        ".docx": extract_docx,
        ".txt": extract_txt,
    }
    if path.suffix.lower() in _IMAGE_EXTENSIONS:
        image_data = path.read_bytes()
        return {
            "source": path.name,
            "format": "image",
            "metadata": {},
            "content": [_image_node(image_data, path.name, source="document")],
        }
    extractor = extractors.get(path.suffix.lower())
    if extractor is None:
        supported = ", ".join([*extractors, *sorted(_IMAGE_EXTENSIONS)])
        raise ValueError(f"Unsupported file type '{path.suffix}'. Supported types: {supported}")

    return extractor(path)


def main() -> int:
    """Utility: Run the document extraction command-line interface.

    Input: Command-line arguments for input and output paths.
    Output: Exit status 0 on success."""
    parser = argparse.ArgumentParser(
        description=(
            "Extract text, tables, and image OCR from PDF, DOCX, PPTX, and "
            "TXT, and common image files into JSON."
        )
    )
    parser.add_argument(
        "input",
        type=Path,
        help="Path to a .pdf, .docx, .pptx, .txt, or supported image file",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output JSON path (defaults to the input path with a .json extension)",
    )
    args = parser.parse_args()

    try:
        result = extract_document(args.input)
        output_path = args.output or args.input.with_suffix(".json")
        if output_path.resolve() == args.input.resolve():
            parser.error("The output path must not overwrite the input document.")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Error: {exc}\n")

    print(f"Wrote extracted content to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

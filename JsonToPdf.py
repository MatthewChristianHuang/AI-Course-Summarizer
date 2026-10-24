"""Render document-extraction JSON as a readable PDF."""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path
from typing import Any


def _paragraph_text(text: Any) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        raise ValueError("Text content in the JSON must be a string.")
    return html.escape(text).replace("\n", "<br/>")


def _table_flowable(rows: Any, styles: Any, page_width: float) -> Any:
    from reportlab.platypus import Paragraph, Table, TableStyle
    from reportlab.lib import colors

    if not isinstance(rows, list) or not rows:
        raise ValueError("A table must contain a non-empty 'rows' list.")

    formatted_rows = []
    for row in rows:
        if not isinstance(row, list):
            raise ValueError("Each table row must be a list of cells.")
        formatted_rows.append(
            [
                Paragraph(_paragraph_text(cell), styles["TableCell"])
                for cell in row
            ]
        )

    column_count = max(len(row) for row in formatted_rows)
    if column_count == 0:
        raise ValueError("A table row must contain at least one cell.")
    for row in formatted_rows:
        row.extend(
            Paragraph("", styles["TableCell"])
            for _ in range(column_count - len(row))
        )

    table = Table(
        formatted_rows,
        colWidths=[page_width / column_count] * column_count,
        repeatRows=1,
        hAlign="LEFT",
    )
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E8EEF5")),
                ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#17324D")),
                ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#B7C2CC")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    return table


def validate_course_document(document: dict[str, Any]) -> None:
    required = {
        "course_title",
        "course_code",
        "lecture_no",
        "learning_outcomes",
        "topics",
        "bloom_level",
    }
    missing = sorted(required.difference(document))
    if missing:
        raise ValueError(
            "Course JSON is missing required field(s): " + ", ".join(missing)
        )

    for field in ("course_title", "course_code"):
        value = document[field]
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"'{field}' must be a non-empty string or null.")

    lecture_no = document["lecture_no"]
    if lecture_no is not None and (
        isinstance(lecture_no, bool) or not isinstance(lecture_no, (int, str))
    ):
        raise ValueError("'lecture_no' must be a string, integer, or null.")
    if isinstance(lecture_no, str) and not lecture_no.strip():
        raise ValueError("'lecture_no' must be a non-empty string or null.")

    outcomes = document["learning_outcomes"]
    if not isinstance(outcomes, list):
        raise ValueError("'learning_outcomes' must be a list of strings.")
    if any(not isinstance(outcome, str) or not outcome.strip() for outcome in outcomes):
        raise ValueError("Each learning outcome must be a non-empty string.")

    topics = document["topics"]
    if not isinstance(topics, list):
        raise ValueError("'topics' must be a list of topic objects.")
    for index, topic in enumerate(topics, start=1):
        if not isinstance(topic, dict):
            raise ValueError(f"Topic {index} must be an object.")
        if not isinstance(topic.get("topic"), str) or not topic["topic"].strip():
            raise ValueError(f"Topic {index} must have a non-empty 'topic' string.")
        subtopics = topic.get("subtopics")
        if not isinstance(subtopics, list):
            raise ValueError(f"Topic {index} 'subtopics' must be a list.")
        if any(not isinstance(item, str) or not item.strip() for item in subtopics):
            raise ValueError(f"Topic {index} subtopics must be non-empty strings.")

    bloom_level = document["bloom_level"]
    if not isinstance(bloom_level, dict):
        raise ValueError("'bloom_level' must be an object.")
    for field in ("level", "bloom_description"):
        value = bloom_level.get(field)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ValueError(f"'bloom_level.{field}' must be a non-empty string or null.")

    provenance = document.get("provenance")
    if provenance is not None:
        if not isinstance(provenance, list):
            raise ValueError("'provenance' must be a list.")
        for index, item in enumerate(provenance, start=1):
            if not isinstance(item, dict):
                raise ValueError(f"Provenance item {index} must be an object.")
            if not isinstance(item.get("field"), str) or not item["field"].strip():
                raise ValueError(f"Provenance item {index} needs a non-empty 'field'.")
            if not isinstance(item.get("status"), str) or item["status"] not in {
                "explicit",
                "inferred",
                "unknown",
            }:
                raise ValueError(
                    f"Provenance item {index} status must be explicit, inferred, or unknown."
                )
            evidence = item.get("evidence")
            if not isinstance(evidence, list):
                raise ValueError(f"Provenance item {index} 'evidence' must be a list.")
            for evidence_index, reference in enumerate(evidence, start=1):
                if not isinstance(reference, dict):
                    raise ValueError(
                        f"Provenance item {index} evidence {evidence_index} must be an object."
                    )
                if any(
                    not isinstance(reference.get(key), str)
                    or not reference[key].strip()
                    for key in ("source", "quote")
                ):
                    raise ValueError(
                        f"Provenance item {index} evidence {evidence_index} "
                        "needs non-empty 'source' and 'quote' strings."
                    )


def build_course_story(document: dict[str, Any]) -> list[Any]:
    from reportlab.platypus import Paragraph, Spacer, KeepTogether
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib import colors
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    import reportlab

    styles = getSampleStyleSheet()
    font_dir = Path(reportlab.__file__).parent / "fonts"
    pdfmetrics.registerFont(TTFont("Vera", str(font_dir / "Vera.ttf")))
    pdfmetrics.registerFont(TTFont("Vera-Bold", str(font_dir / "VeraBd.ttf")))
    font_names = {"Helvetica": "Vera", "Helvetica-Bold": "Vera-Bold"}
    for style in styles.byName.values():
        if getattr(style, "fontName", None) in font_names:
            style.fontName = font_names[style.fontName]

    styles.add(
        ParagraphStyle(
            name="CourseTitle",
            parent=styles["Title"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#17324D"),
            fontSize=23,
            leading=29,
            spaceAfter=8,
        )
    )
    styles.add(
        ParagraphStyle(
            name="CourseMeta",
            parent=styles["Normal"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#5B6570"),
            fontSize=11,
            leading=15,
            spaceAfter=4,
        )
    )
    styles.add(
        ParagraphStyle(
            name="CourseSection",
            parent=styles["Heading2"],
            textColor=colors.HexColor("#245B82"),
            fontSize=15,
            leading=19,
            spaceBefore=15,
            spaceAfter=8,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="CourseTopic",
            parent=styles["Heading3"],
            textColor=colors.HexColor("#17324D"),
            spaceBefore=8,
            spaceAfter=3,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="CourseBody",
            parent=styles["BodyText"],
            fontSize=10.5,
            leading=15,
            leftIndent=16,
            firstLineIndent=-10,
            bulletIndent=3,
            spaceAfter=5,
        )
    )
    styles.add(
        ParagraphStyle(
            name="BloomBox",
            parent=styles["BodyText"],
            backColor=colors.HexColor("#EEF4F8"),
            borderColor=colors.HexColor("#C6D7E4"),
            borderWidth=0.7,
            borderPadding=10,
            fontSize=10.5,
            leading=15,
            spaceBefore=3,
        )
    )

    story: list[Any] = [
        Spacer(1, 24),
        Paragraph(
            _paragraph_text(document["course_title"] or "Course title not stated"),
            styles["CourseTitle"],
        ),
        Paragraph(
            _paragraph_text(
                f"Course {document['course_code'] or 'not stated'}  |  "
                f"Lecture {document['lecture_no'] if document['lecture_no'] is not None else 'not stated'}"
            ),
            styles["CourseMeta"],
        ),
        Spacer(1, 12),
        Paragraph("Learning Outcomes", styles["CourseSection"]),
    ]
    if document["learning_outcomes"]:
        for outcome in document["learning_outcomes"]:
            story.append(
                Paragraph(
                    f"&bull; {_paragraph_text(outcome)}",
                    styles["CourseBody"],
                )
            )
    else:
        story.append(
            Paragraph("No learning outcomes could be established from the source.", styles["CourseBody"])
        )

    story.append(Paragraph("Topics and Subtopics", styles["CourseSection"]))
    if document["topics"]:
        for topic in document["topics"]:
            topic_content: list[Any] = [
                Paragraph(_paragraph_text(topic["topic"]), styles["CourseTopic"])
            ]
            topic_content.extend(
                Paragraph(
                    f"&bull; {_paragraph_text(subtopic)}",
                    styles["CourseBody"],
                )
                for subtopic in topic["subtopics"]
            )
            story.append(KeepTogether(topic_content))
    else:
        story.append(
            Paragraph("No topics could be established from the source.", styles["CourseBody"])
        )

    bloom = document["bloom_level"]
    bloom_level = bloom["level"] or "Not determined"
    bloom_description = (
        bloom["bloom_description"] or "The source does not provide enough evidence."
    )
    story.extend(
        [
            Paragraph("Bloom’s Taxonomy", styles["CourseSection"]),
            Paragraph(
                f"<b>{_paragraph_text(bloom_level)}</b><br/>"
                f"{_paragraph_text(bloom_description)}",
                styles["BloomBox"],
            ),
        ]
    )
    provenance = document.get("provenance", [])
    if provenance:
        story.append(Paragraph("Source Evidence", styles["CourseSection"]))
        for item in provenance:
            status = item["status"].capitalize()
            story.append(
                Paragraph(
                    f"<b>{_paragraph_text(item['field'])} ({status})</b>",
                    styles["CourseBody"],
                )
            )
            for reference in item["evidence"]:
                story.append(
                    Paragraph(
                        f"{_paragraph_text(reference['source'])}: "
                        f"“{_paragraph_text(reference['quote'])}”",
                        styles["CourseBody"],
                    )
                )
    return story


def build_story(document: dict[str, Any], page_width: float) -> list[Any]:
    from reportlab.platypus import Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib import colors
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    import reportlab

    styles = getSampleStyleSheet()
    font_dir = Path(reportlab.__file__).parent / "fonts"
    pdfmetrics.registerFont(TTFont("Vera", str(font_dir / "Vera.ttf")))
    pdfmetrics.registerFont(TTFont("Vera-Bold", str(font_dir / "VeraBd.ttf")))
    font_names = {"Helvetica": "Vera", "Helvetica-Bold": "Vera-Bold"}
    for style in styles.byName.values():
        if getattr(style, "fontName", None) in font_names:
            style.fontName = font_names[style.fontName]
    styles.add(
        ParagraphStyle(
            name="DocumentTitle",
            parent=styles["Title"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#17324D"),
            spaceAfter=8,
        )
    )
    styles.add(
        ParagraphStyle(
            name="DocumentMeta",
            parent=styles["Normal"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#5B6570"),
            fontSize=9,
            leading=12,
            spaceAfter=3,
        )
    )
    styles.add(
        ParagraphStyle(
            name="SectionHeading",
            parent=styles["Heading2"],
            textColor=colors.HexColor("#245B82"),
            spaceBefore=10,
            spaceAfter=5,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="DocumentBody",
            parent=styles["BodyText"],
            fontSize=10,
            leading=14,
            spaceAfter=7,
            splitLongWords=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="TableCell",
            parent=styles["BodyText"],
            fontSize=8.5,
            leading=11,
            splitLongWords=True,
        )
    )

    def append_image_summary(image: dict[str, Any]) -> None:
        story.append(
            Paragraph(
                _paragraph_text(f"Image: {image.get('name', 'embedded image')}"),
                styles["SectionHeading"],
            )
        )
        children = image.get("children", [])
        if not isinstance(children, list):
            raise ValueError("Image 'children' must be a list.")
        for child in children:
            if not isinstance(child, dict):
                raise ValueError("Image children must be JSON objects.")
            child_type = child.get("type")
            if child_type == "text":
                text = _paragraph_text(child.get("text", ""))
                if text:
                    story.append(Paragraph(text, styles["DocumentBody"]))
            elif child_type == "chart":
                labels = child.get("labels", [])
                label_text = ", ".join(
                    label for label in labels if isinstance(label, str)
                ) if isinstance(labels, list) else ""
                summary = "Chart-like image detected (heuristic)."
                if label_text:
                    summary += f" Detected labels: {label_text}"
                story.append(Paragraph(_paragraph_text(summary), styles["DocumentBody"]))
        story.append(Spacer(1, 6))

    title = document.get("metadata", {}).get("title") or document.get("source") or "Document"
    story: list[Any] = [Paragraph(_paragraph_text(title), styles["DocumentTitle"])]
    metadata = document.get("metadata", {})
    author = metadata.get("author") if isinstance(metadata, dict) else None
    source = document.get("source")
    details = [value for value in (author, source) if isinstance(value, str) and value]
    if details:
        story.append(Paragraph(_paragraph_text(" | ".join(details)), styles["DocumentMeta"]))
    story.append(Spacer(1, 12))

    content = document["content"]
    for index, item in enumerate(content, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Content item {index} must be a JSON object.")

        item_type = item.get("type")
        if item_type == "page":
            number = item.get("number", index)
            story.append(Paragraph(f"Page {number}", styles["SectionHeading"]))
            text = _paragraph_text(item.get("text", ""))
            if text:
                story.append(Paragraph(text, styles["DocumentBody"]))
            blocks = item.get("blocks", [])
            if not isinstance(blocks, list):
                raise ValueError(f"Page {number} 'blocks' must be a list.")
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "image":
                    append_image_summary(block)
        elif item_type == "slide":
            number = item.get("number", index)
            story.append(Paragraph(f"Slide {number}", styles["SectionHeading"]))
            blocks = item.get("blocks", [])
            if not isinstance(blocks, list):
                raise ValueError(f"Slide {number} 'blocks' must be a list.")
            for block in blocks:
                if not isinstance(block, dict):
                    raise ValueError(f"Blocks in slide {number} must be JSON objects.")
                if block.get("type") == "table":
                    story.append(_table_flowable(block.get("rows"), styles, page_width))
                    story.append(Spacer(1, 8))
                elif block.get("type") == "image":
                    append_image_summary(block)
                else:
                    text = _paragraph_text(block.get("text", ""))
                    if text:
                        story.append(Paragraph(text, styles["DocumentBody"]))
        elif item_type == "paragraph":
            text = _paragraph_text(item.get("text", ""))
            if text:
                style_name = item.get("style", "")
                if isinstance(style_name, str) and style_name.lower().startswith("heading"):
                    story.append(Paragraph(text, styles["SectionHeading"]))
                else:
                    story.append(Paragraph(text, styles["DocumentBody"]))
        elif item_type == "table":
            story.append(_table_flowable(item.get("rows"), styles, page_width))
            story.append(Spacer(1, 8))
        elif item_type == "image":
            append_image_summary(item)
        else:
            raise ValueError(
                f"Unsupported content type {item_type!r} in item {index}."
            )

    return story


def convert_json_to_pdf(input_path: Path, output_path: Path) -> None:
    """Convert a course-outline JSON file or extracted-document JSON to PDF."""
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate

    if not input_path.is_file():
        raise FileNotFoundError(f"Input file does not exist: {input_path}")
    if input_path.resolve() == output_path.resolve():
        raise ValueError("The output path must not overwrite the input JSON file.")

    try:
        document = json.loads(input_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    if not isinstance(document, dict):
        raise ValueError("The JSON root must be an object.")
    course_fields = {
        "course_title",
        "course_code",
        "lecture_no",
        "learning_outcomes",
        "topics",
        "bloom_level",
    }
    is_course_outline = bool(course_fields.intersection(document))
    if is_course_outline:
        validate_course_document(document)
        metadata = {}
    else:
        metadata = document.get("metadata", {})
        if not isinstance(metadata, dict):
            raise ValueError("The JSON 'metadata' value must be an object.")
        if not isinstance(document.get("content"), list):
            raise ValueError("The JSON must contain a 'content' list.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    left_margin = right_margin = 0.7 * inch
    pdf = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=left_margin,
        rightMargin=right_margin,
        topMargin=0.65 * inch,
        bottomMargin=0.65 * inch,
        title=str(
            document.get("course_title")
            or metadata.get("title")
            or document.get("source")
            or "Document"
        ),
        author=str(metadata.get("author") or ""),
    )
    story = (
        build_course_story(document)
        if is_course_outline
        else build_story(document, letter[0] - left_margin - right_margin)
    )
    pdf.build(story)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render document-extraction JSON as a readable PDF."
    )
    parser.add_argument("input", type=Path, help="Path to a document parser .json file")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="Output PDF path (defaults to the input path with a .pdf extension)",
    )
    args = parser.parse_args()
    output_path = args.output or args.input.with_suffix(".pdf")

    try:
        convert_json_to_pdf(args.input, output_path)
    except (FileNotFoundError, OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"Error: {exc}\n")

    print(f"Wrote readable PDF to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

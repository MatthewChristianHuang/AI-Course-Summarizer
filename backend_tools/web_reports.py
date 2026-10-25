"""PDF report helpers for lecture, course, and school views."""

from __future__ import annotations

from html import escape
from pathlib import Path
from typing import Any


def render_pdf(
    output_path: Path,
    title: str,
    subtitle: str,
    sections: list[tuple[str, list[str]]],
) -> None:
    """Utility: Render titled plain-text sections into a styled PDF.

    Input: Output path, title, subtitle, and heading/entry sections.
    Output: None; writes the PDF file."""
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_CENTER
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    styles = getSampleStyleSheet()
    styles.add(
        ParagraphStyle(
            name="ReportTitle",
            parent=styles["Title"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#17324d"),
            fontSize=22,
            leading=28,
            spaceAfter=8,
        )
    )
    styles.add(
        ParagraphStyle(
            name="ReportSubtitle",
            parent=styles["Normal"],
            alignment=TA_CENTER,
            textColor=colors.HexColor("#526477"),
            fontSize=10,
            leading=14,
            spaceAfter=16,
        )
    )
    styles.add(
        ParagraphStyle(
            name="ReportHeading",
            parent=styles["Heading2"],
            textColor=colors.HexColor("#245b82"),
            spaceBefore=12,
            spaceAfter=5,
            keepWithNext=True,
        )
    )
    styles.add(
        ParagraphStyle(
            name="ReportBody",
            parent=styles["BodyText"],
            fontSize=10,
            leading=14,
            leftIndent=12,
            firstLineIndent=-8,
            spaceAfter=5,
            splitLongWords=True,
        )
    )

    story: list[Any] = [
        Spacer(1, 12),
        Paragraph(escape(title), styles["ReportTitle"]),
        Paragraph(escape(subtitle), styles["ReportSubtitle"]),
    ]
    for heading, entries in sections:
        story.append(Paragraph(escape(heading), styles["ReportHeading"]))
        if entries:
            for entry in entries:
                story.append(
                    Paragraph(f"&bull; {escape(entry)}", styles["ReportBody"])
                )
        else:
            story.append(
                Paragraph("No information recorded.", styles["ReportBody"])
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    document = SimpleDocTemplate(
        str(output_path),
        pagesize=letter,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.65 * inch,
        bottomMargin=0.65 * inch,
        title=title,
        author="Course Summarizer",
    )
    document.build(story)

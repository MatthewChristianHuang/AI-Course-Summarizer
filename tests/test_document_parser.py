import unittest
from pathlib import Path
from unittest.mock import patch

from pptx.enum.shapes import MSO_SHAPE_TYPE

from backend_tools.DocumentParser import extract_pptx


class LinkedImage:
    @property
    def blob(self) -> bytes:
        raise ValueError("no embedded image")


class LinkedPictureShape:
    shape_type = MSO_SHAPE_TYPE.PICTURE
    name = "Linked Picture"
    image = LinkedImage()
    has_text_frame = False
    has_table = False


class TextShape:
    shape_type = MSO_SHAPE_TYPE.TEXT_BOX
    name = "Slide title"
    has_text_frame = True
    has_table = False

    class TextFrame:
        class Paragraph:
            text = "Business IT alignment"

        paragraphs = [Paragraph()]

    text_frame = TextFrame()


class DocumentParserTests(unittest.TestCase):
    def test_pptx_linked_image_does_not_abort_slide_extraction(self) -> None:
        class Slide:
            shapes = [LinkedPictureShape(), TextShape()]

        class CoreProperties:
            title = "Test"

        class Presentation:
            slides = [Slide()]
            core_properties = CoreProperties()

        with (
            patch("pptx.Presentation", return_value=Presentation()),
            self.assertLogs("backend_tools.DocumentParser", level="WARNING") as logs,
        ):
            document = extract_pptx(Path("presentation.pptx"))

        blocks = document["content"][0]["blocks"]
        self.assertEqual(len(blocks), 2)
        self.assertEqual(
            blocks[0],
            {
                "type": "image",
                "name": "Linked Picture",
                "source": "slide:1",
                "embedded": False,
                "children": [],
            },
        )
        self.assertEqual(blocks[1]["text"], "Business IT alignment")
        self.assertIn("not embedded", logs.output[0])


if __name__ == "__main__":
    unittest.main()

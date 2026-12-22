
import io
import unittest

from PIL import Image
from werkzeug.datastructures import FileStorage

from whatsapp_media_utils import (
    validate_product_media,
    generate_product_media_filename,
)


def make_upload(content, filename):
    return FileStorage(
        stream=io.BytesIO(content),
        filename=filename
    )


def make_png():
    buffer = io.BytesIO()
    Image.new("RGB", (10, 10)).save(buffer, format="PNG")
    return buffer.getvalue()


class ProductMediaValidationTests(unittest.TestCase):

    def test_valid_png(self):
        upload = make_upload(make_png(), "product.png")
        media_type, extension, size = validate_product_media(upload)

        self.assertEqual(media_type, "IMAGE")
        self.assertEqual(extension, ".png")
        self.assertGreater(size, 0)

    def test_reject_extension_mismatch(self):
        upload = make_upload(make_png(), "product.jpg")

        with self.assertRaises(ValueError):
            validate_product_media(upload)

    def test_reject_invalid_pdf(self):
        upload = make_upload(b"NOT A PDF FILE", "document.pdf")

        with self.assertRaises(ValueError):
            validate_product_media(upload)

    def test_reject_invalid_mp4(self):
        upload = make_upload(b"NOT AN MP4 FILE", "video.mp4")

        with self.assertRaises(ValueError):
            validate_product_media(upload)

    def test_reject_unsupported_extension(self):
        upload = make_upload(b"some content", "document.docx")

        with self.assertRaises(ValueError):
            validate_product_media(upload)

    def test_reject_empty_file(self):
        upload = make_upload(b"", "empty.pdf")

        with self.assertRaises(ValueError):
            validate_product_media(upload)

    def test_reject_oversized_image(self):

        oversized_content = b"x" * (10 * 1024 * 1024 + 1)

        upload = make_upload(
            oversized_content,
            "large_image.png"
        )

        with self.assertRaisesRegex(
            ValueError,
            "File size exceeds the 10 MB limit."
        ):
            validate_product_media(upload)

    def test_unique_filenames(self):
        first = generate_product_media_filename(".png")
        second = generate_product_media_filename(".png")

        self.assertNotEqual(first, second)
        self.assertTrue(first.endswith(".png"))
        self.assertTrue(second.endswith(".png"))

    def test_reject_unsupported_filename_generation(self):
        with self.assertRaises(ValueError):
            generate_product_media_filename(".exe")


if __name__ == "__main__":
    unittest.main()

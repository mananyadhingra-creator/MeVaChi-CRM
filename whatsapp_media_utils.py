import os
import uuid

from PIL import Image
from werkzeug.utils import secure_filename


ALLOWED_MEDIA = {
    ".jpg": {"type": "IMAGE", "max_size": 10 * 1024 * 1024},
    ".jpeg": {"type": "IMAGE", "max_size": 10 * 1024 * 1024},
    ".png": {"type": "IMAGE", "max_size": 10 * 1024 * 1024},
    ".webp": {"type": "IMAGE", "max_size": 10 * 1024 * 1024},
    ".mp4": {"type": "VIDEO", "max_size": 100 * 1024 * 1024},
    ".pdf": {"type": "PDF", "max_size": 25 * 1024 * 1024},
}


IMAGE_FORMATS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}


def get_file_size(file_storage):
    """Return uploaded file size without changing its current position."""

    stream = file_storage.stream
    current_position = stream.tell()

    stream.seek(0, os.SEEK_END)
    size = stream.tell()

    stream.seek(current_position)

    return size


def validate_product_media(file_storage):
    """
    Validate extension, size and basic file signature.

    Returns:
        (media_type, extension, file_size)

    Raises:
        ValueError for invalid uploads.
    """

    if not file_storage or not file_storage.filename:
        raise ValueError("Please select a file.")

    original_filename = secure_filename(file_storage.filename)

    if not original_filename:
        raise ValueError("Invalid filename.")

    extension = os.path.splitext(original_filename)[1].lower()

    if extension not in ALLOWED_MEDIA:
        raise ValueError("Only JPG, JPEG, PNG, WEBP, MP4 and PDF files are allowed.")

    rules = ALLOWED_MEDIA[extension]
    file_size = get_file_size(file_storage)

    if file_size <= 0:
        raise ValueError("The uploaded file is empty.")

    if file_size > rules["max_size"]:
        max_mb = rules["max_size"] // (1024 * 1024)
        raise ValueError(f"File size exceeds the {max_mb} MB limit.")

    stream = file_storage.stream
    stream.seek(0)

    try:
        if extension in IMAGE_FORMATS:
            try:
                image = Image.open(stream)
                actual_format = image.format
                image.verify()
            except Exception:
                raise ValueError("Invalid or corrupted image file.")

            if actual_format != IMAGE_FORMATS[extension]:
                raise ValueError("File extension does not match actual image format.")

        elif extension == ".pdf":
            signature = stream.read(5)

            if signature != b"%PDF-":
                raise ValueError("Invalid PDF file.")

        elif extension == ".mp4":
            stream.seek(4)
            signature = stream.read(4)

            if signature != b"ftyp":
                raise ValueError("Invalid MP4 file.")

    finally:
        stream.seek(0)

    return rules["type"], extension, file_size


def generate_product_media_filename(extension):
    """Generate a unique, unpredictable storage filename."""

    extension = extension.lower()

    if extension not in ALLOWED_MEDIA:
        raise ValueError("Unsupported media extension.")

    return f"{uuid.uuid4().hex}{extension}"

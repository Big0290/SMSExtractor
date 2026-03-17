"""
ios_sources – Additional iOS data sources for forensic extraction.
"""

from .call_history import extract_call_history
from .notes import extract_notes
from .safari import extract_safari_history
from .photos import extract_photos, PhotoRecord, resolve_photo_path

__all__ = [
    "extract_call_history",
    "extract_notes",
    "extract_safari_history",
    "extract_photos",
    "PhotoRecord",
    "resolve_photo_path",
]

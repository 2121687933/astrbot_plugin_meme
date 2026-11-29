"""表情包插件的小工具包。"""

from .collect import (
    IMAGE_MAGIC,
    MAX_IMAGE_MB,
    Found,
    ImageError,
    cleanup,
    file_sha1,
    guess_ext,
    has_image,
    iter_images,
    normalize_file,
    resolve_image,
)
from .emotion import EMOTIONS, KEYWORDS, describe, detect, label, normalize
from .importer import (
    ImportResult,
    discover_dirs,
    guess_emotion,
    import_many,
    import_path,
    iter_zip_images,
    walk_images,
)
from .store import Meme, MemeStore, now

__all__ = [
    "EMOTIONS",
    "Found",
    "IMAGE_MAGIC",
    "ImportResult",
    "ImageError",
    "KEYWORDS",
    "MAX_IMAGE_MB",
    "Meme",
    "MemeStore",
    "cleanup",
    "discover_dirs",
    "describe",
    "detect",
    "file_sha1",
    "guess_emotion",
    "guess_ext",
    "has_image",
    "import_many",
    "import_path",
    "iter_images",
    "iter_zip_images",
    "label",
    "normalize",
    "normalize_file",
    "now",
    "resolve_image",
    "walk_images",
]

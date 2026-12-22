# SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
# SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

"""Hash computation with source identity checks and scalable image reads."""
from __future__ import annotations

import hashlib
import io
import os
import stat
import tempfile
import threading
import zlib
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path

from ._fileio import open_source
from .archive import ArchiveLimits, DEFAULT_ARCHIVE_LIMITS, checked_member
from .catalog import Source, _identity
from .sources import ChangedDuringHashError, HashError, SourceStaleError

HASH_ALGORITHMS = ("crc32", "md5", "sha256", "ahash", "dhash", "phash")
IMAGE = {"ahash", "dhash", "phash"}
# This is deliberately a buffering split, not an eligibility limit.  Mounted
# resources may be much larger; SpooledTemporaryFile transparently moves them
# to disk rather than retaining their compressed payload in process memory.
IN_MEMORY_IMAGE_BYTES = 32 * 1024 * 1024
# A decoded-header routing threshold, not an eligibility limit.  It prevents a
# highly-compressed but enormous raster from taking the fast full-resolution
# path; such images still run through the serialized thumbnail pipeline.
FAST_PATH_MAX_PIXELS = 16 * 1024 * 1024
_LARGE_IMAGE_SEMAPHORE = threading.BoundedSemaphore(1)

from PIL import Image, UnidentifiedImageError

# Capture Pillow's host-selected default without changing its process-global
# setting.
DEFAULT_IMAGE_MAX_PIXELS = Image.MAX_IMAGE_PIXELS
_IMAGE_MAX_PIXELS_LOCK = threading.Lock()


class UnsupportedImageError(HashError):
    code = "unsupported_image"


class ImageProcessingError(HashError):
    """A valid/attempted image exhausted a system or decoder resource."""
    code = "hash_failed"


class ImageTooLargeError(HashError):
    """An image exceeds RFG's fixed pixel limit."""
    code = "image_too_large"


def _open_image(input_file):
    """Open one image under a temporary Pillow pixel-limit setting.

    Pillow consults MAX_IMAGE_PIXELS only while opening an image, so keep this
    process-global mutation within this narrow lock.
    Decoding, verification, and hashing deliberately run after it is released.
    """
    with _IMAGE_MAX_PIXELS_LOCK:
        previous_limit = Image.MAX_IMAGE_PIXELS
        try:
            Image.MAX_IMAGE_PIXELS = DEFAULT_IMAGE_MAX_PIXELS
            image = Image.open(input_file)
            width, height = image.size
            if DEFAULT_IMAGE_MAX_PIXELS is not None and width * height > DEFAULT_IMAGE_MAX_PIXELS:
                image.close()
                raise ImageTooLargeError("image exceeds the fixed pixel limit")
            return image
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
            raise ImageTooLargeError("image exceeds the fixed pixel limit") from error
        finally:
            Image.MAX_IMAGE_PIXELS = previous_limit


def hash_profile(algorithm: str) -> str | None:
    return "imagehash-8-v1" if algorithm in IMAGE else None


def _declares_image(source: Source) -> bool:
    """Return Pillow-backed filename indication for a source or ZIP member.

    This is deliberately derived at runtime rather than maintained as an
    extension allowlist: Pillow builds can expose different plugins and file
    extensions.  It is only a filename signal.  ``Image.open`` and decoding
    below remain authoritative, so a matching suffix cannot make arbitrary
    bytes into an image.
    """
    Image.init()
    extension = Path(source.filename).suffix.lower()
    image_format = Image.registered_extensions().get(extension)
    return image_format is not None and image_format in Image.OPEN


def _image_hash(function, image) -> str:
    """Hash the first frame without changing imagehash's conversion behavior."""
    try:
        # Containers such as GIF, TIFF, and ICO can expose multiple frames.
        # imagehash performs its own grayscale conversion, so avoid a separate
        # conversion here and preserve the established PNG hash semantics.
        image.seek(0)
    except (EOFError, OSError, ValueError) as error:
        raise UnsupportedImageError("source is not a supported image") from error
    return str(function(image, hash_size=8))


def _spool_io(callable_):
    """Run explicit temporary-payload I/O with a retryable failure boundary.

    Pillow's OSError while opening/verifying a container is an invalid-image
    result.  Direct spool writes are infrastructure I/O instead (for
    example disk full after rollover), so callers must not conflate them.
    """
    try:
        return callable_()
    except OSError as error:
        raise ImageProcessingError("temporary image storage is unavailable") from error


class _SpoolReader:
    """Pillow file-object adapter that preserves spool I/O error semantics."""
    def __init__(self, payload) -> None:
        self.payload = payload

    def read(self, *args):
        return _spool_io(lambda: self.payload.read(*args))

    def readline(self, *args):
        # Some Pillow plugins use this while probing a container, even though
        # Image.open's documented minimal file interface omits it.
        return _spool_io(lambda: self.payload.readline(*args))

    def seek(self, *args):
        return _spool_io(lambda: self.payload.seek(*args))

    def tell(self):
        return _spool_io(self.payload.tell)

    def close(self):
        """Satisfy decoders that close their input without closing our spool."""
        # compute_hash() verifies and then re-seeks this shared payload to hash it.
        # Closing the wrapped SpooledTemporaryFile here would break that path.
        pass


def _verify(root: Path, source: Source) -> Path:
    path = root / source.relative_path
    try:
        if path.is_symlink() or not path.is_file():
            raise SourceStaleError("source is unavailable")
        # Ensure resolved path does not escape the resource root.
        try:
            path.resolve(strict=True).relative_to(root.resolve(strict=True))
        except (OSError, ValueError):
            raise SourceStaleError("source is unavailable")
        st = path.stat()
    except (OSError, ValueError) as error:
        raise SourceStaleError("source is unavailable") from error
    _verify_stat(st, source)
    return path


def _verify_stat(st: os.stat_result, source: Source) -> None:
    if not stat.S_ISREG(st.st_mode):
        raise SourceStaleError("source is unavailable")
    expected_size = source.physical_size if source.member is not None else source.size
    if (st.st_size, st.st_mtime_ns, *_identity(st)) != (
            expected_size, source.mtime_ns, source.device, source.inode):
        raise SourceStaleError("source changed since scan")


def _verify_handle(handle, source: Source) -> os.stat_result:
    st = os.fstat(handle.fileno())
    _verify_stat(st, source)
    return st


@contextmanager
def _verified_archive(root: Path, source: Source, archive_limits: ArchiveLimits):
    """Keep metadata validation and consumption on one fstat-verified handle."""
    path = _verify(root, source)
    try:
        with open_source(path) as handle:
            _verify_handle(handle, source)
            # Detect replacement between the initial path check and open, even
            # when the descriptor still refers to the original container.
            _verify(root, source)
            with zipfile.ZipFile(handle) as archive:
                info = checked_member(archive, source, archive_limits)
                yield archive, info
                try:
                    _verify_handle(handle, source)
                    _verify(root, source)
                except (SourceStaleError, OSError) as error:
                    raise ChangedDuringHashError("source changed during hash") from error
    except (OSError, zipfile.BadZipFile, KeyError, ValueError,
            RuntimeError, NotImplementedError, EOFError) as error:
        raise SourceStaleError("archive member is unavailable") from error


@contextmanager
def _verified_file(root: Path, source: Source):
    path = _verify(root, source)
    try:
        handle = open_source(path)
    except OSError as error:
        raise SourceStaleError("source is unavailable") from error
    with handle:
        try:
            before = _verify_handle(handle, source)
            _verify(root, source)
        except OSError as error:
            raise SourceStaleError("source is unavailable") from error
        yield handle
        try:
            _verify(root, source)
            after = _verify_handle(handle, source)
        except (SourceStaleError, OSError) as error:
            raise ChangedDuringHashError("source changed during hash") from error
        # On filesystems that track status changes in ctime, this also detects
        # changes such as a rename away and back with the original mtime intact.
        if before.st_ctime_ns != after.st_ctime_ns:
            raise ChangedDuringHashError("source changed during hash")


def _chunks(root: Path, source: Source, archive_limits: ArchiveLimits = DEFAULT_ARCHIVE_LIMITS):
    if source.member is not None:
        with _verified_archive(root, source, archive_limits) as (archive, info):
            with archive.open(info) as member:
                while chunk := member.read(1024 * 1024):
                    yield chunk
        return
    with _verified_file(root, source) as input_file:
        while chunk := input_file.read(1024 * 1024):
            yield chunk


def compute_hash(root: Path, source: Source, algorithm: str,
                 archive_limits: ArchiveLimits = DEFAULT_ARCHIVE_LIMITS) -> tuple[str, str]:
    if algorithm not in HASH_ALGORITHMS:
        raise HashError("unsupported hash algorithm")
    if algorithm == "crc32" and source.member is not None:
        with _verified_archive(root, source, archive_limits) as (_archive, info):
            return f"{info.CRC:08x}", "reused"
    if algorithm in {"crc32", "md5", "sha256"}:
        if algorithm == "crc32":
            value = 0
            with closing(_chunks(root, source, archive_limits)) as chunks:
                for chunk in chunks:
                    value = zlib.crc32(chunk, value)
            return f"{value & 0xffffffff:08x}", "computed"
        digest = hashlib.new(algorithm)
        with closing(_chunks(root, source, archive_limits)) as chunks:
            for chunk in chunks:
                digest.update(chunk)
        return digest.hexdigest(), "computed"
    # Always stream through a spool.  Unlike a bytearray this has no payload
    # cap and rolls over to an unnamed disk file after the performance split.
    try:
        declared_image = _declares_image(source)
        import imagehash
        functions = {"ahash": imagehash.average_hash, "dhash": imagehash.dhash, "phash": imagehash.phash}
        with tempfile.SpooledTemporaryFile(max_size=IN_MEMORY_IMAGE_BYTES, mode="w+b") as payload:
            size = 0
            with closing(_chunks(root, source, archive_limits)) as chunks:
                for chunk in chunks:
                    _spool_io(lambda: payload.write(chunk))
                    size += len(chunk)
            _spool_io(lambda: payload.seek(0))
            # Container payload is authoritative: this accepts a real PNG with
            # an unknown extension and rejects text merely named .png.
            with _open_image(_SpoolReader(payload)) as image:
                width, height = image.size
                image.verify()
                actual_image = image.format is not None
            # Eligibility is extension OR container signal.  A declared image
            # whose payload could not be verified has already raised above.
            if not (declared_image or actual_image):
                raise UnsupportedImageError("source is not a supported image")
            # This is only a work-routing decision: no byte count or decoded
            # dimensions are rejected.  Header dimensions are available before
            # loading the full raster, including for compressed PNGs.
            large = size > IN_MEMORY_IMAGE_BYTES or width * height > FAST_PATH_MAX_PIXELS
            _spool_io(lambda: payload.seek(0))
            if not large:
                # Preserve the established in-memory code path and hash values
                # for normal-sized images.
                data = _spool_io(payload.read)
                with _open_image(io.BytesIO(data)) as image:
                    return _image_hash(functions[algorithm], image), "computed"
            # Large decode/hash work is serialized to avoid concurrent decoder
            # allocations. draft() lets compatible formats avoid full-res work;
            # thumbnail bounds the imagehash input without exposing spool paths.
            with _LARGE_IMAGE_SEMAPHORE:
                # A header-large image can have a tiny compressed payload. Move
                # it to disk too, so it receives the same large-route storage
                # characteristics as a byte-large source.
                _spool_io(payload.rollover)
                _spool_io(lambda: payload.seek(0))
                with _open_image(_SpoolReader(payload)) as image:
                    try:
                        image.draft("RGB", (2048, 2048))
                    except (OSError, ValueError):
                        pass
                    try:
                        image.seek(0)
                    except (EOFError, OSError, ValueError) as error:
                        raise UnsupportedImageError("source is not a supported image") from error
                    image.thumbnail((2048, 2048), Image.Resampling.LANCZOS, reducing_gap=3.0)
                    return _image_hash(functions[algorithm], image), "computed"
    except HashError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as error:
        raise UnsupportedImageError("source is not a supported image") from error
    except (MemoryError, OverflowError) as error:
        raise ImageProcessingError("image processing exceeded available resources") from error

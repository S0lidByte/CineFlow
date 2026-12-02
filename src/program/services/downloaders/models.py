import math
from collections.abc import Iterable
from datetime import datetime
from typing import Any, Literal

import regex
from pydantic import BaseModel, Field

from program.media.item import ProcessedItemType
from program.settings import settings_manager

DEFAULT_VIDEO_EXTENSIONS = ["mp4", "mkv", "avi"]
ALLOWED_VIDEO_EXTENSIONS = [
    "mp4",
    "mkv",
    "avi",
    "mov",
    "wmv",
    "flv",
    "m4v",
    "webm",
    "mpg",
    "mpeg",
    "m2ts",
    "ts",
]

_REGULAR_EPISODE_MARKER_PATTERN = regex.compile(
    r"\b(?:S0*[1-9]\d*E\d{1,3}|[1-9]\d*x\d{1,3})\b",
    regex.IGNORECASE,
)

ANIME_SPECIALS_PATTERN = regex.compile(
    r"\b(OVA\d*|OAD\d*|NCED(?:v?\d+(?:v\d+)?)?|NCOP(?:v?\d+(?:v\d+)?)?|ED\d+(?:v\d+)?|OP(?:v?\d+)(?:v\d+)?|SP\d+)\b",
    regex.IGNORECASE,
)
# Bare uppercase OP/ED/NC tokens with delimiters (excluding e.g. NC-17)
ANIME_BARE_DELIMITED_SPECIAL_PATTERN = regex.compile(
    r"(?:^|[\s._/\-\[\(])(?:OP|ED|NC)(?:v\d+)?(?!(?:-\d))(?:$|[\s._/\-\]\)])"
)
# Bare lowercase/any-case OP/ED/SP/NC when standalone stem (ed.mkv, opv2.mkv, nc.mkv, sp.mkv)
# or trailing extra suffix before tags/extension (Show - ed [1080p].mkv, Show - sp.mkv).
ANIME_BARE_STEM_OR_TRAILING_SPECIAL_PATTERN = regex.compile(
    r"(?:^(?:OP|ED|SP|NC)(?:[._-]?v\d+)?$|(?:\s[-–]\s*|\[\s*|\.)(?:OP|ED|SP|NC)(?:[._-]?v\d+)?(?!(?:-\d))(?=\s*(?:\[|\(|$)))",
    regex.IGNORECASE,
)
MOVIE_SPECIAL_EXTRA_PATTERN = regex.compile(
    r"\b(NCED(?:v?\d+(?:v\d+)?)?|NCOP(?:v?\d+(?:v\d+)?)?)\b",
    regex.IGNORECASE,
)
_MOVIE_SPECIAL_FOLDER_TOKEN_PATTERN = regex.compile(
    r"^(?:NCED(?:s|v?\d+(?:v\d+)?)?|NCOP(?:s|v?\d+(?:v\d+)?)?)$",
    regex.IGNORECASE,
)
_ANIME_SPECIAL_FOLDER_TOKEN_PATTERN = regex.compile(
    r"^(?:OVAs?\d*|OADs?\d*|ED\d+(?:v\d+)?|OP(?:v?\d+)(?:v\d+)?|SP\d+)$",
    regex.IGNORECASE,
)
_ANIME_BARE_FOLDER_TOKEN_PATTERN = regex.compile(
    r"^(?:OPs?|EDs?|SPs?|NCs?)(?:v\d+)?$",
    regex.IGNORECASE,
)
_SPECIAL_FOLDER_MODIFIER_WORDS = frozenset(
    {"bonus", "extra", "extras", "special", "specials", "creditless", "clean"}
)


def _is_special_folder(
    segment: str,
    *,
    allow_bare_ambiguous: bool,
    movie_only: bool,
) -> bool:
    """Return True when a single directory segment is a dedicated special/extra label."""
    raw_tokens = [t for t in regex.split(r"[\s&+,_:;\-/]+", segment.strip()) if t]
    if not raw_tokens:
        return False

    has_unambiguous = False
    has_bare_special = False

    for raw_token in raw_tokens:
        token = raw_token.strip("()[]")
        if not token:
            continue
        lower = token.lower()
        if lower in _SPECIAL_FOLDER_MODIFIER_WORDS or (
            token.isdigit() and (has_unambiguous or has_bare_special)
        ):
            continue
        if _MOVIE_SPECIAL_FOLDER_TOKEN_PATTERN.fullmatch(token):
            has_unambiguous = True
            continue
        if movie_only:
            return False
        if _ANIME_SPECIAL_FOLDER_TOKEN_PATTERN.fullmatch(token):
            has_unambiguous = True
            continue
        if allow_bare_ambiguous and _ANIME_BARE_FOLDER_TOKEN_PATTERN.fullmatch(token):
            has_bare_special = True
            continue
        return False

    return has_unambiguous or (allow_bare_ambiguous and has_bare_special)


def _is_anime_special_file(
    *,
    filename: str,
    path: str | None,
    filetype: ProcessedItemType,
) -> bool:
    """Return True only when filename or a dedicated special subfolder indicates an anime special/extra."""
    target_name = filename or ""
    stem = target_name.rsplit(".", 1)[0] if "." in target_name else target_name
    segments = [seg for seg in (path or "").replace("\\", "/").split("/") if seg]
    dir_segments = segments[:-1] if len(segments) >= 2 else []
    has_regular_episode = bool(_REGULAR_EPISODE_MARKER_PATTERN.search(target_name))

    if filetype == "movie":
        if MOVIE_SPECIAL_EXTRA_PATTERN.search(target_name):
            return True
        return any(
            _is_special_folder(
                seg,
                allow_bare_ambiguous=False,
                movie_only=True,
            )
            for seg in dir_segments
        )

    if ANIME_SPECIALS_PATTERN.search(target_name):
        return True

    if not has_regular_episode and (
        ANIME_BARE_DELIMITED_SPECIAL_PATTERN.search(target_name)
        or ANIME_BARE_STEM_OR_TRAILING_SPECIAL_PATTERN.search(stem)
    ):
        return True

    return any(
        _is_special_folder(
            seg,
            allow_bare_ambiguous=not has_regular_episode,
            movie_only=False,
        )
        for seg in dir_segments
    )


VALID_VIDEO_EXTENSIONS = (
    [
        ext
        for ext in settings_manager.settings.downloaders.video_extensions
        if ext in ALLOWED_VIDEO_EXTENSIONS
    ]
) or DEFAULT_VIDEO_EXTENSIONS

movie_min_filesize = settings_manager.settings.downloaders.movie_filesize_mb_min
movie_max_filesize = settings_manager.settings.downloaders.movie_filesize_mb_max
episode_min_filesize = settings_manager.settings.downloaders.episode_filesize_mb_min
episode_max_filesize = settings_manager.settings.downloaders.episode_filesize_mb_max

# constraints for filesizes, follows the format tuple(min, max)
MOVIE_MIN_FILESIZE, MOVIE_MAX_FILESIZE = (
    max(movie_min_filesize, 0),
    movie_max_filesize if movie_max_filesize > 0 else float("inf"),
)

EPISODE_MIN_FILESIZE, EPISODE_MAX_FILESIZE = (
    max(episode_min_filesize, 0),
    episode_max_filesize if episode_max_filesize > 0 else float("inf"),
)


class NotCachedException(Exception):
    """Exception raised for torrents that are not cached"""


class NoMatchingFilesException(Exception):
    """Exception raised for torrents that do not match the expected files"""


class TorrentContentMismatchException(NoMatchingFilesException):
    """Torrent files are valid but belong to different media than the requested item."""


class InvalidDebridFileException(Exception):
    """Exception raised for errors creating a DebridFile"""


class BitrateLimitExceededException(InvalidDebridFileException):
    """Exception raised when a file is under the configured minimum average bitrate"""


def calculate_average_bitrate(filesize_bytes: int, runtime_minutes: float) -> float:
    """Average bitrate proxy used by riven-ts (MiB per minute of runtime)."""

    if not math.isfinite(runtime_minutes) or runtime_minutes <= 0:
        raise ValueError("runtime_minutes must be a positive finite number")
    return filesize_bytes / runtime_minutes / (1024 * 1024)


class DebridFile(BaseModel):
    """Represents a file from a debrid service"""

    file_id: int | None
    filename: str
    filesize: int
    download_url: str | None = None

    @classmethod
    def create(
        cls,
        filesize_bytes: int,
        filename: str,
        filetype: ProcessedItemType,
        path: str | None = None,
        file_id: int | None = None,
        limit_filesize: bool = True,
        runtime_minutes: float | None = None,
    ) -> "DebridFile":
        """Factory method to validate and create a DebridFile"""

        filename_lower = filename.lower() if filename else ""

        if "sample" in filename_lower:
            raise InvalidDebridFileException(f"Skipping sample file: '{filename}'")

        if not any(filename_lower.endswith(ext) for ext in VALID_VIDEO_EXTENSIONS):
            raise InvalidDebridFileException(f"Skipping non-video file: '{filename}'")

        if _is_anime_special_file(filename=filename, path=path, filetype=filetype):
            raise InvalidDebridFileException(
                f"Skipping anime special: '{path or filename}'"
            )

        if limit_filesize:
            filesize_mb = filesize_bytes / 1_000_000

            # Determine limits dynamically, respecting overrides if present
            if filetype == "movie":
                min_default = (
                    settings_manager.settings.downloaders.movie_filesize_mb_min
                )
                max_default = (
                    settings_manager.settings.downloaders.movie_filesize_mb_max
                )
                min_limit = settings_manager.get_setting("min_filesize", min_default)
                max_limit = settings_manager.get_setting("max_filesize", max_default)
            elif filetype in ["show", "season", "episode"]:
                min_default = (
                    settings_manager.settings.downloaders.episode_filesize_mb_min
                )
                max_default = (
                    settings_manager.settings.downloaders.episode_filesize_mb_max
                )
                min_limit = settings_manager.get_setting("min_filesize", min_default)
                max_limit = settings_manager.get_setting("max_filesize", max_default)
            else:
                min_limit = 0
                max_limit = float("inf")

            # Ensure safe values
            min_limit = min_limit if min_limit is not None and min_limit >= 0 else 0
            max_limit = (
                max_limit if max_limit is not None and max_limit > 0 else float("inf")
            )

            if not (min_limit <= filesize_mb <= max_limit):
                raise InvalidDebridFileException(
                    f"Skipping {filetype} file: '{filename}' - filesize: {round(filesize_mb, 2)}MB is outside the allowed range of {min_limit}MB to {max_limit}MB"
                )

        # Optional average bitrate floor (riven-ts parity). Requires runtime.
        effective_runtime = runtime_minutes
        if effective_runtime is None:
            override_runtime = settings_manager.get_setting("runtime_minutes", None)
            if override_runtime is not None:
                try:
                    effective_runtime = float(override_runtime)
                except (TypeError, ValueError):
                    effective_runtime = None

        if (
            effective_runtime is not None
            and math.isfinite(effective_runtime)
            and effective_runtime > 0
        ):
            if filetype == "movie":
                min_bitrate = (
                    settings_manager.settings.downloaders.movie_min_avg_bitrate
                )
            elif filetype in ["show", "season", "episode"]:
                min_bitrate = (
                    settings_manager.settings.downloaders.episode_min_avg_bitrate
                )
            else:
                min_bitrate = 0.0

            if min_bitrate and min_bitrate > 0:
                bitrate = calculate_average_bitrate(filesize_bytes, effective_runtime)
                if bitrate < min_bitrate:
                    raise BitrateLimitExceededException(
                        f"Skipping {filetype} file: '{filename}' - average bitrate "
                        f"{bitrate:.3f} MiB/min is under the configured minimum "
                        f"{min_bitrate:.3f} MiB/min"
                    )

        return cls(filename=filename, filesize=filesize_bytes, file_id=file_id)

    def to_dict(self) -> dict[str, Any]:
        """Convert the DebridFile to a dictionary"""

        return {
            "filename": self.filename,
            "filesize": self.filesize,
            "file_id": self.file_id,
            "download_url": self.download_url,
        }


class TorrentContainer(BaseModel):
    """Represents a collection of files from an infohash from a debrid service"""

    infohash: str
    files: list[DebridFile] = Field(default_factory=list[DebridFile])
    torrent_id: int | str | None = None  # Cached torrent_id to avoid re-adding
    torrent_info: "TorrentInfo | None" = None  # Cached info to avoid re-fetching

    @property
    def cached(self) -> bool:
        """Check if the torrent is cached"""

        return len(self.files) > 0

    @property
    def file_ids(self) -> list[int]:
        """Get the file ids of the cached files"""

        return [file.file_id for file in self.files if file.file_id is not None]

    def contains_file_ids(self, file_ids: Iterable[int]) -> bool:
        """Return True when requested file IDs are non-empty and all exist in this cached container."""

        requested_ids = set(file_ids)
        if not requested_ids or not self.cached:
            return False
        return requested_ids.issubset(self.file_ids)

    def contains_files(self, files: Iterable[DebridFile]) -> bool:
        """Return True when all requested files exist in this cached container."""

        requested = list(files)
        if not requested or not self.cached:
            return False
        if all(file.file_id is not None for file in requested) and self.file_ids:
            return self.contains_file_ids(
                file.file_id for file in requested if file.file_id is not None
            )
        cached_keys = {(file.filename, file.filesize) for file in self.files}
        return all((file.filename, file.filesize) in cached_keys for file in requested)

    def to_dict(self) -> dict[str, Any]:
        """Convert the TorrentContainer to a dictionary including the infohash"""

        return {
            "infohash": self.infohash,
            "files": {file.file_id: file.to_dict() for file in self.files if file},
        }


class TorrentFile(BaseModel):
    """Represents a file within a torrent"""

    id: int
    path: str
    bytes: int
    selected: Literal[0, 1]
    download_url: str

    @property
    def filename(self) -> str:
        """Extract the filename from the path"""

        return self.path.split("/")[-1]


class TorrentInfo(BaseModel):
    """Torrent information from a debrid service"""

    id: int | str
    name: str
    status: str | None = None
    infohash: str | None = None
    progress: float | None = None
    bytes: int | None = None
    created_at: datetime | None = None
    expires_at: datetime | None = None
    completed_at: datetime | None = None
    alternative_filename: str | None = None

    # Real-Debrid only
    files: dict[int, TorrentFile] = Field(default_factory=dict[int, TorrentFile])

    # Real-Debrid download links
    links: list[str] = Field(default_factory=list)

    @property
    def size_mb(self) -> float:
        """Convert bytes to megabytes"""

        return self.bytes / 1_000_000 if self.bytes else 0

    @property
    def cached(self) -> bool:
        """Check if the torrent is cached"""

        return len(self.files) > 0


class DownloadedTorrent(BaseModel):
    """Represents the result of a download operation"""

    id: int | str
    infohash: str
    container: TorrentContainer
    info: TorrentInfo


class UserInfo(BaseModel):
    """Normalized user information across different debrid services"""

    service: Literal["realdebrid", "debridlink", "alldebrid"]
    username: str | None = None
    email: str | None = None
    user_id: int | str
    premium_status: Literal["free", "premium"]
    premium_expires_at: datetime | None = None
    premium_days_left: int | None = None

    # Service-specific fields (optional)
    points: int | None = None  # Real-Debrid
    total_downloaded_bytes: int | None = None
    cooldown_until: datetime | None = None


class UnrestrictedLink(BaseModel):
    download: str
    filename: str
    filesize: int

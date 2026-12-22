"""Instagram posts: photos and carousels (posts with several slides).

yt-dlp is a video downloader, so it treats a photo as "a video without formats". It does
report the photo's image links, though: they're listed as the slide's thumbnails. This module
turns yt-dlp's raw result for a post into a :class:`PostInfo` with one :class:`Slide` per photo
or video. ``engine.py`` does the downloading.

Single videos and reels aren't handled here; they stay on the normal video path.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

PREVIEW_PX = 240          # smallest image that still looks sharp as a slide preview
TITLE_CAPTION_CHARS = 70  # how much of the caption goes into the title

_HOST_RX = re.compile(r"^(?:www\.|m\.)?instagram\.com$", re.IGNORECASE)
# /p/ID, /reel/ID, /reels/ID, /tv/ID, each optionally after a user name (or /share).
_POST_PATH_RX = re.compile(r"^(?:/[^/]+)?/(?:p|tv|reels?)/(?!audio(?:/|$))([\w-]+)/?", re.IGNORECASE)
# Size limit in an image link, e.g. "stp=dst-jpg_e35_p640x640_sh2.08" (missing on the full-size one).
_SIZE_IN_URL_RX = re.compile(r"[_=][sp](\d+)x(\d+)(?=[_&]|$)")
_PRIVATE_ID_EXTRA = 28    # links to private posts have 28 extra characters after the post's ID


@dataclass(frozen=True)
class Slide:
    number: int                       # 1-based position in the post
    kind: str                         # "photo" or "video"
    image_urls: tuple[str, ...] = ()  # the photo (or the video's cover), largest first
    preview_url: str | None = None    # a small version for the slide picker
    duration: float | None = None
    # yt-dlp's result for this slide; what the engine downloads for a video.
    info: dict = field(default_factory=dict, repr=False, compare=False)

    @property
    def is_photo(self) -> bool:
        return self.kind == "photo"


@dataclass(frozen=True)
class PostInfo:
    id: str                           # the ID in the post's address, e.g. "BoHk1haB5tM"
    author: str | None                # user name, without @
    caption: str
    slides: tuple[Slide, ...]

    @property
    def url(self) -> str:
        return f"https://www.instagram.com/p/{self.id}/"

    @property
    def title(self) -> str:
        first_line = next((line.strip() for line in self.caption.splitlines() if line.strip()), "")
        if len(first_line) > TITLE_CAPTION_CHARS:
            first_line = first_line[:TITLE_CAPTION_CHARS].rstrip() + "…"
        by = f"Post by {self.author}" if self.author else "Instagram post"
        return f"{by}: {first_line}" if first_line else by

    @property
    def base_name(self) -> str:
        """Start of every file name, e.g. "nasa_BoHk1haB5tM"."""
        author = re.sub(r"[^\w.]", "", self.author or "").strip(".") or "instagram"
        return f"{author}_{self.short_id}"

    @property
    def short_id(self) -> str:
        return self.id[:-_PRIVATE_ID_EXTRA] if len(self.id) > _PRIVATE_ID_EXTRA else self.id

    @property
    def photos(self) -> int:
        return sum(s.is_photo for s in self.slides)

    @property
    def videos(self) -> int:
        return len(self.slides) - self.photos

    @property
    def summary(self) -> str:
        """"5 photos", "1 photo", "3 photos and 2 videos"."""
        parts = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in ((self.photos, "photo"), (self.videos, "video"))
                 if n]
        return " and ".join(parts)

    def pick(self, numbers: tuple[int, ...]) -> list[Slide]:
        """The slides with these numbers, in post order; all of them if ``numbers`` is empty."""
        return [s for s in self.slides if not numbers or s.number in numbers]

    def file_stem(self, slide: Slide) -> str:
        """"nasa_BoHk1haB5tM_03" in a carousel, "nasa_BoHk1haB5tM" for a single photo."""
        return self.base_name if len(self.slides) == 1 else f"{self.base_name}_{slide.number:02d}"


def is_instagram(url: str | None) -> bool:
    return bool(_HOST_RX.match(urlparse(url or "").hostname or ""))


def is_post_url(url: str | None) -> bool:
    return is_instagram(url) and bool(_POST_PATH_RX.match(urlparse(url or "").path))


def _id_from_url(url: str | None) -> str | None:
    if not is_post_url(url):
        return None
    path = urlparse(url or "").path
    if path.lower().startswith("/share/"):
        return None  # a share link has its own ID, not the post's
    return _POST_PATH_RX.match(path).group(1)


def _images(entry: dict) -> tuple[tuple[str, ...], str | None]:
    """(image links, largest first; a small one for the preview).

    yt-dlp lists them from worst to best. Without a login Instagram leaves out the sizes, so the
    order is all there is to go by; with sizes, the largest wins (the full picture over an
    equally wide square crop).
    """
    thumbs = [t for t in entry.get("thumbnails") or [] if t.get("url")]
    if not thumbs and entry.get("thumbnail"):
        thumbs = [{"url": entry["thumbnail"]}]
    if thumbs and all(t.get("width") and t.get("height") for t in thumbs):
        thumbs = sorted(thumbs, key=lambda t: t["width"] * t["height"])  # stable: ties keep yt-dlp's order
    if not thumbs:
        return (), None

    def width(t: dict) -> int | None:
        m = _SIZE_IN_URL_RX.search(t["url"])
        return t.get("width") or (int(m.group(1)) if m else None)

    big_enough = [(w, i) for i, t in enumerate(thumbs) if (w := width(t)) and w >= PREVIEW_PX]
    preview = thumbs[min(big_enough)[1]]["url"] if big_enough else thumbs[-1]["url"]
    urls = tuple(dict.fromkeys(t["url"] for t in reversed(thumbs)))
    return urls, preview


def parse_post(info: dict, url: str | None = None) -> PostInfo | None:
    """The photos and videos in yt-dlp's unprocessed result for a post.

    Returns None for a single video or reel. A carousel is always a post, even when all its
    slides are videos.
    """
    carousel = info.get("_type") == "playlist"
    if not carousel and (info.get("formats") or info.get("url")):
        return None
    entries = [e for e in info.get("entries") or [] if e] if carousel else [info]
    # process_ie_result() needs these on every slide; yt-dlp only sets them on the post.
    shared = {k: info[k] for k in ("extractor", "extractor_key", "webpage_url", "original_url",
                                   "webpage_url_basename", "webpage_url_domain") if info.get(k)}
    slides = []
    for number, entry in enumerate(entries, start=1):
        is_video = bool(entry.get("formats") or entry.get("url"))
        images, preview = _images(entry)
        if not is_video and not images:
            continue  # nothing to save; the other slides keep their numbers
        slides.append(Slide(number, "video" if is_video else "photo", images, preview,
                            entry.get("duration") if is_video else None, {**shared, **entry}))
    if not slides:
        return None
    return PostInfo(
        id=_id_from_url(url) or _id_from_url(info.get("webpage_url")) or str(info.get("id") or "post"),
        author=info.get("channel") or info.get("uploader_id"),
        caption=(info.get("description") or "").strip(),
        slides=tuple(slides),
    )


def to_jpeg(data: bytes) -> bytes | None:
    """``data`` as a JPG. JPGs are returned untouched (no quality loss); other image types are
    converted. None if it isn't an image Pillow can read."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()  # raises if the file is cut off
            if img.format == "JPEG":
                return data
            out = io.BytesIO()
            extra = {"icc_profile": img.info["icc_profile"]} if img.info.get("icc_profile") else {}
            img.convert("RGB").save(out, "JPEG", quality=95, subsampling=0, **extra)
            return out.getvalue()
    except Exception:  # noqa: BLE001 - Pillow raises many types for unreadable images
        return None

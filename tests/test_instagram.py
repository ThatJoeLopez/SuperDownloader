"""Instagram photos and carousels: reading yt-dlp's result, downloading slides, and the picker.

yt-dlp's Instagram reader is replaced by canned results in the shape it really returns; the files
come from the local media server. Set VD_INSTAGRAM_TESTS=1 to also check a few public posts.
"""

import io
import os

import pytest
import yt_dlp

from app import instagram
from app.engine import FORMATS_BY_KEY, CheckRequest, DownloadJob, Engine
from app.errors import Status, classify_error
from app.history import History, HistoryEntry
from tests.conftest import requires_ffmpeg
from tests.test_ui import FakeEngine, _display_available, check, finish, make_app, pump, visible  # noqa: F401

POST = "https://www.instagram.com/p/BoHk1haB5tM/"
REEL = "https://www.instagram.com/reel/Chunk8-jurw/"
CAPTION = "First line of the caption\n\nMore text 🎉 #tag"


# ---- links ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    (POST, True),
    (POST + "?img_index=3&igsh=abc", True),
    ("https://instagram.com/reel/Chunk8-jurw", True),
    ("https://www.instagram.com/reels/Cop84x6u7CP/", True),
    ("https://www.instagram.com/nasa/p/DhOfe18DDlr/", True),
    ("https://www.instagram.com/share/p/BAJbFzXYz1/", True),
    ("https://www.instagram.com/nasa/", False),
    ("https://www.instagram.com/stories/nasa/", False),
    ("https://www.instagram.com/reels/audio/123/", False),
    ("https://notinstagram.com/p/BoHk1haB5tM/", False),
    ("https://www.youtube.com/watch?v=abc", False),
    (None, False),
])
def test_is_post_url(url, expected):
    assert instagram.is_post_url(url) is expected


# ---- reading yt-dlp's result ------------------------------------------------------------------------

def photo(*urls, **kw):
    return {"id": "x", "formats": [], "thumbnails": [u if isinstance(u, dict) else {"url": u} for u in urls], **kw}


def carousel(entries, **kw):
    return {"_type": "playlist", "id": "BoHk1haB5tM", "title": "Post by nasa", "channel": "nasa",
            "description": CAPTION, "extractor": "Instagram", "extractor_key": "Instagram",
            "webpage_url": POST, "entries": entries, **kw}


def test_single_video_is_not_a_post():
    assert instagram.parse_post({"id": "a", "formats": [{"url": "v.mp4"}], "thumbnails": [{"url": "t"}]}) is None


def test_mixed_carousel():
    post = instagram.parse_post(carousel([
        photo("https://cdn/1"),
        {"id": "v", "formats": [{"url": "https://cdn/v.mp4"}], "duration": 12.3, "thumbnails": [{"url": "https://c"}]},
        photo(),  # nothing to save: left out, and the next slide keeps its number
        photo("https://cdn/4"),
    ]), POST + "?img_index=2")
    assert [(s.number, s.kind) for s in post.slides] == [(1, "photo"), (2, "video"), (4, "photo")]
    assert post.summary == "2 photos and 1 video"
    assert post.url == POST  # without the tracking part
    assert post.title == "Post by nasa: First line of the caption"
    assert [post.file_stem(s) for s in post.slides] == [f"nasa_BoHk1haB5tM_0{n}" for n in (1, 2, 4)]
    assert [s.number for s in post.pick((4, 1))] == [1, 4]
    assert post.slides[1].duration == 12.3
    assert post.slides[1].info["extractor_key"] == "Instagram"  # yt-dlp needs it to download the slide


def test_photo_sizes():
    # Logged out: no sizes, listed worst to best, and the best one has no size limit in its link.
    urls = [f"https://cdn/a.jpg?stp=dst-jpg_e35_p{n}x{n}_tt6&x=1" for n in (150, 240, 640)]
    [slide] = instagram.parse_post(photo(*urls, "https://cdn/a.jpg?stp=dst-jpg_e35_tt6")).slides
    assert slide.image_urls[0] == "https://cdn/a.jpg?stp=dst-jpg_e35_tt6"
    assert slide.preview_url == urls[1]
    # Logged in: sizes are given. The full picture beats the square crop, whatever the order.
    [slide] = instagram.parse_post(photo(
        {"url": "full", "width": 1080, "height": 1350}, {"url": "small", "width": 320, "height": 400},
        {"url": "square", "width": 1080, "height": 1080})).slides
    assert slide.image_urls == ("full", "square", "small") and slide.preview_url == "small"


def test_names_are_safe():
    post = instagram.parse_post(photo("u", id="abc", channel="../we ird/..name."))
    assert post.base_name == "weird..name_abc"
    long_id = "BoHk1haB5tM" + "x" * 28  # private posts
    post = instagram.parse_post(photo("u"), f"https://www.instagram.com/p/{long_id}/")
    assert long_id in post.url and post.base_name == "instagram_BoHk1haB5tM"
    assert post.title == "Instagram post"


def _image(fmt, size=(40, 50), **kw) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, fmt, **kw)
    return buf.getvalue()


def test_to_jpeg():
    from PIL import Image
    original = _image("JPEG", quality=60)
    assert instagram.to_jpeg(original) is original  # saved exactly as Instagram sent it
    converted = Image.open(io.BytesIO(instagram.to_jpeg(_image("WEBP"))))
    assert (converted.format, converted.size) == ("JPEG", (40, 50))
    assert instagram.to_jpeg(b"<html>not an image</html>") is None
    assert instagram.to_jpeg(_image("JPEG", (400, 400), quality=95)[:900]) is None  # cut off


# ---- messages ----------------------------------------------------------------------------------------

def test_messages_dont_say_video():
    login = classify_error("[Instagram] abc: Instagram sent an empty media response. If it is not, then use "
                           "--cookies-from-browser or --cookies for the authentication")
    assert login.status is Status.NEEDS_LOGIN and "Instagram" in login.message
    nothing = classify_error("[Instagram] abc: No media found")
    assert nothing.status is Status.UNSUPPORTED
    for info in (login, nothing):
        assert "This video" not in info.message
    for text in ("Unable to extract data; please report this issue", "HTTP Error 429: Too Many Requests"):
        profile = classify_error(f"[instagram:user] nasa: {text}")
        assert profile.status is Status.UNSUPPORTED and "whole Instagram profile" in profile.message
    # Being offline is still reported as that.
    assert classify_error("[instagram:user] nasa: getaddrinfo failed").status is Status.NETWORK


# ---- downloading ----------------------------------------------------------------------------------------

@pytest.fixture
def posts(monkeypatch, media_dir, media_server):
    """Instagram links answered from here. Returns {url: result}, with a mixed carousel and a reel."""
    for name, data in (("p1.jpg", _image("JPEG", (108, 135))), ("p2.webp", _image("WEBP", (108, 108))),
                       ("broken.jpg", b"oops")):
        (media_dir / name).write_bytes(data)
    if not (media_dir / "clip.mp4").exists():
        pytest.skip("no media")

    def video(**kw):
        return {"id": "v", "title": "Video by nasa", "thumbnails": [{"url": f"{media_server}/p1.jpg"}],
                "formats": [{"url": f"{media_server}/clip.mp4", "format_id": "0", "ext": "mp4"}], "duration": 6, **kw}

    results = {
        POST: lambda: carousel([photo(f"{media_server}/p1.jpg"), video(), photo(f"{media_server}/p2.webp")]),
        REEL: lambda: video(description=CAPTION, extractor="Instagram", extractor_key="Instagram", webpage_url=REEL),
    }
    real = yt_dlp.YoutubeDL.extract_info
    seen = []

    def extract_info(self, url, download=True, *args, process=True, **kw):
        if not instagram.is_instagram(url):
            return real(self, url, download, *args, process=process, **kw)
        assert process is False and download is False
        assert self.params["ignore_no_formats_error"] is True
        seen.append(url)
        return results[url]()

    monkeypatch.setattr(yt_dlp.YoutubeDL, "extract_info", extract_info)
    results["seen"] = seen
    return results


@requires_ffmpeg
def test_check_and_download_mixed_carousel(posts, tmp_path):
    res = Engine().check_link(CheckRequest(POST))
    assert res.ok, res.result
    assert res.url == POST and res.playlist is None and res.caption == CAPTION
    assert res.video.title.startswith("Post by nasa") and res.video.uploader == "nasa"
    assert [f.key for f in res.formats] == ["original", "edit", "prores"]  # for the video in it

    steps = set()
    job = DownloadJob([res.url], None, tmp_path, name_prefix="Nike_", save_caption=True)
    r = Engine().download(job, lambda p: steps.add((p.item, p.items, p.unit)))
    assert r.failures == [] and (r.count, r.unit) == (3, "slide")
    folder = tmp_path / "Nike_nasa_BoHk1haB5tM"
    assert r.files == [folder / f"Nike_nasa_BoHk1haB5tM_{n}" for n in ("01.jpg", "02.mp4", "03.jpg")]
    assert {(1, 3, "slide"), (2, 3, "slide"), (3, 3, "slide")} <= steps
    assert (folder / "Nike_nasa_BoHk1haB5tM.txt").read_text(encoding="utf-8").strip() == CAPTION
    assert len(list(folder.iterdir())) == 4  # nothing left over
    from PIL import Image
    assert Image.open(r.files[2]).format == "JPEG"  # it was a WebP

    # Again: nothing is overwritten.
    again = Engine().download(job, lambda p: None)
    assert again.files[0].name == "Nike_nasa_BoHk1haB5tM_01 (1).jpg"
    assert all(f.exists() for f in r.files + again.files) and len(list(folder.iterdir())) == 8


@requires_ffmpeg
def test_one_slide_goes_straight_into_the_folder(posts, tmp_path):
    r = Engine().download(DownloadJob([POST], None, tmp_path, slides=(3,)), lambda p: None)
    assert r.files == [tmp_path / "nasa_BoHk1haB5tM_03.jpg"]
    assert list(tmp_path.iterdir()) == r.files  # no caption unless asked for


@requires_ffmpeg
def test_video_slide_uses_the_chosen_format(posts, tmp_path):
    r = Engine().download(DownloadJob([POST], None, tmp_path, fmt=FORMATS_BY_KEY["prores"], slides=(1, 2)),
                          lambda p: None)
    assert [f.name for f in r.files] == ["nasa_BoHk1haB5tM_01.jpg", "nasa_BoHk1haB5tM_02.mov"]


@requires_ffmpeg
def test_single_photo(posts, media_server, tmp_path):
    posts[POST] = lambda: photo(f"{media_server}/p1.jpg", channel="nasa", description="", webpage_url=POST)
    res = Engine().check_link(CheckRequest(POST))
    assert res.ok and res.formats == [] and res.qualities == [] and res.post.summary == "1 photo"
    r = Engine().download(DownloadJob([POST], None, tmp_path, save_caption=True), lambda p: None)
    assert list(tmp_path.iterdir()) == r.files == [tmp_path / "nasa_BoHk1haB5tM.jpg"]  # empty caption: no file


@requires_ffmpeg
def test_reel_stays_a_video_and_is_read_once(posts, tmp_path):
    res = Engine().check_link(CheckRequest(REEL))
    assert res.ok and res.post is None and res.qualities and res.caption == CAPTION
    posts["seen"].clear()
    r = Engine().download(DownloadJob([REEL], res.qualities[0], tmp_path, save_caption=True), lambda p: None)
    assert [f.name for f in r.files] == ["Video by nasa.mp4"] and (r.count, r.unit) == (1, "video")
    assert (tmp_path / "Video by nasa.txt").exists()
    assert posts["seen"] == [REEL]


@requires_ffmpeg
def test_share_link_leads_to_the_post(posts):
    share = "https://www.instagram.com/share/p/BAJbFzXYz1/"
    posts[share] = lambda: {"_type": "url", "url": POST}
    res = Engine().check_link(CheckRequest(share))
    assert res.ok and res.url == POST


@requires_ffmpeg
def test_a_bad_slide_doesnt_stop_the_others(posts, media_server, tmp_path):
    posts[POST] = lambda: carousel([
        photo(f"{media_server}/broken.jpg"),
        photo(f"{media_server}/p1.jpg", f"{media_server}/broken.jpg"),  # the best size is broken: use the next
        photo(f"{media_server}/missing.jpg"),
    ])
    r = Engine().download(DownloadJob([POST], None, tmp_path), lambda p: None)
    assert [f.name for f in r.files] == ["nasa_BoHk1haB5tM_02.jpg"]
    assert [t for t, _ in r.failures] == ["Slide 1", "Slide 3"]
    assert [f.name for f in r.files[0].parent.iterdir()] == ["nasa_BoHk1haB5tM_02.jpg"]

    r = Engine().download(DownloadJob([POST], None, tmp_path / "none", slides=(1, 3)), lambda p: None)
    assert r.files == [] and r.error is not None
    assert list((tmp_path / "none").iterdir()) == []  # no empty folder left behind


@requires_ffmpeg
def test_interrupted_photo_is_retried(posts, monkeypatch, tmp_path):
    real, failed = yt_dlp.YoutubeDL.urlopen, []

    def urlopen(self, req):
        if not failed:
            failed.append(1)
            raise yt_dlp.networking.exceptions.TransportError("connection reset")
        return real(self, req)

    monkeypatch.setattr(yt_dlp.YoutubeDL, "urlopen", urlopen)
    r = Engine().download(DownloadJob([POST], None, tmp_path, slides=(1,)), lambda p: None)
    assert failed and len(r.files) == 1


@requires_ffmpeg
def test_cancel_between_slides(posts, tmp_path):
    e = Engine()

    def on_progress(p):
        if p.item == 2:
            e.cancel()

    r = e.download(DownloadJob([POST], None, tmp_path, save_caption=True), on_progress)
    assert r.cancelled and [f.name for f in r.files] == ["nasa_BoHk1haB5tM_01.jpg"]
    assert list(r.files[0].parent.iterdir()) == r.files


@requires_ffmpeg
def test_post_that_cant_be_read(posts, tmp_path):
    def private():
        raise yt_dlp.utils.ExtractorError("[Instagram] x: login required", expected=True)

    posts[POST] = private
    assert Engine().check_link(CheckRequest(POST)).result.status is Status.NEEDS_LOGIN
    r = Engine().download(DownloadJob([POST], None, tmp_path), lambda p: None)
    assert r.error.status is Status.NEEDS_LOGIN


# ---- the window -------------------------------------------------------------------------------------------

gui = pytest.mark.skipif(not _display_available(), reason="no display")


class PostEngine(FakeEngine):
    """Answers with a post: five photos and a video, or only photos if the link says so."""

    def _check(self, req):
        entries = [photo(f"https://cdn/{i}") for i in range(6 if "photos" in req.url else 5)]
        if "photos" not in req.url:
            entries.append({"id": "v", "formats": [{"url": "https://cdn/v"}], "duration": 65, "thumbnails": []})
        return Engine._post_result(instagram.parse_post(carousel(entries)))


@pytest.fixture
def no_previews(monkeypatch):
    monkeypatch.setattr("app.ui_main.fetch_thumbnail", lambda url: _image("JPEG") if url else None)


@gui
def test_pick_slides_and_download_again_from_history(make_app, no_previews):  # noqa: F811
    eng = PostEngine()
    app = make_app(eng)
    check(app, POST)
    pump(app, 0.5)
    assert visible(app, "slides") and visible(app, "options") and not visible(app, "playlist")
    assert "5 photos and 1 video" in app.meta_label.cget("text")
    assert app.format_menu.winfo_ismapped() and "photos" in app.format_label.cget("text")
    assert not app.quality_menu.winfo_ismapped()
    assert app.slides.count_label.cget("text") == "6 of 6 slides selected"
    assert app.slides.tiles[0]._images and not app.slides.tiles[5]._images  # the video has no picture here

    app.toggle_more()
    pump(app, 0.2)
    assert app.caption_check.winfo_ismapped() and not app.clip_check.winfo_ismapped()
    app.caption_var.set(True)
    app.slides.toggle_all()
    app.start_download()
    pump(app, 0.2)
    assert "at least one slide" in app.banner_text.cget("text") and eng.jobs == []

    for n in (2, 6):
        app.slides.tiles[n - 1].picture._label.event_generate("<Button-1>")  # where a real click lands
    app.update()
    assert app.slides.selected == (2, 6)
    app.start_download()
    pump(app, 0.1)
    app.slides.tiles[0].toggle()  # ignored while downloading
    assert app.slides.selected == (2, 6)
    finish(app)
    assert eng.jobs[0].slides == (2, 6) and eng.jobs[0].save_caption and eng.jobs[0].urls == [POST]

    app.redownload(app.history.entries[0])
    assert pump(app, 5, lambda: app.stage == "checked")
    assert app.slides.selected == (2, 6) and app.caption_var.get()


@gui
def test_all_slides_and_photo_only_post(make_app, no_previews):  # noqa: F811
    eng = PostEngine()
    app = make_app(eng)
    check(app, "https://www.instagram.com/p/photos/")
    pump(app, 0.3)
    assert app.photo_note.winfo_ismapped() and not app.format_menu.winfo_ismapped()
    app.start_download()
    finish(app)
    assert eng.jobs[0].slides == () and eng.jobs[0].fmt.key == "original" and not eng.jobs[0].save_caption
    # Back to an ordinary video: the menus return and the slides are gone.
    app.engine = FakeEngine()
    check(app, "https://www.youtube.com/watch?v=1")
    pump(app, 0.2)
    assert app.quality_menu.winfo_ismapped() and app.format_menu.winfo_ismapped()
    assert not visible(app, "slides") and not app.photo_note.winfo_ismapped() and app.slides.tiles == []
    app.toggle_more()
    pump(app, 0.2)
    assert app.clip_check.winfo_ismapped() and not app.caption_check.winfo_ismapped()


@gui
@requires_ffmpeg
def test_pasting_several_links_saves_whole_posts(make_app, posts, tmp_path):  # noqa: F811
    app = make_app(Engine())
    app.accept_text(f"{POST}\n{REEL}")
    finish(app, 20)
    names = sorted(f.name for f in (tmp_path / "out").rglob("*.*"))
    assert names == ["Video by nasa.mp4"] + [f"nasa_BoHk1haB5tM_{n}" for n in ("01.jpg", "02.mp4", "03.jpg")]
    entry = next(e for e in app.history.entries if e.url == POST)
    assert (entry.count, entry.unit, entry.failed_count) == (3, "slide", 0)
    assert entry.title.startswith("Post by nasa")


def test_history_keeps_the_choice():
    History().add(HistoryEntry(url=POST, title="t", ok=True, count=2, unit="slide", slides=[2, 6], save_caption=True))
    [e] = History().entries
    assert e.slides == [2, 6] and e.save_caption and e.unit == "slide"


# ---- live ---------------------------------------------------------------------------------------------------

@pytest.mark.network
@pytest.mark.skipif(os.environ.get("VD_INSTAGRAM_TESTS") != "1", reason="set VD_INSTAGRAM_TESTS=1 for live posts")
@pytest.mark.parametrize("url,photos,videos", [
    (POST, 5, 0),
    ("https://www.instagram.com/p/BqvsDleB3lV/", 1, 0),
    ("https://www.instagram.com/p/BQ0eAlwhDrw/", 0, 3),
])
def test_live_posts(url, photos, videos, tmp_path):
    from PIL import Image
    res = Engine().check_link(CheckRequest(url))
    assert res.ok, res.result
    assert (res.post.photos, res.post.videos) == (photos, videos)
    r = Engine().download(DownloadJob([res.url], None, tmp_path), lambda p: None)
    assert r.failures == [] and len(r.files) == photos + videos
    for f in r.files:
        if f.suffix == ".jpg":
            assert Image.open(f).width >= 1080

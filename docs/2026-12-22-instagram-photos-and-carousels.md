# Super Downloader 2.1.0: Instagram photos and carousels (2026-12-22)

## What changed

- Photo posts and carousels download. Before, photo posts failed ("Something went wrong" or "Couldn't find a video").
- Carousels of videos show the real title, and History keeps the post's link. Before, the title was a random file name and
  History stored a temporary file link.
- A slide picker, an optional caption file, and clearer messages for Instagram problems, including profile links.

## How it works

yt-dlp only downloads videos, but it lists each photo's image links as the slide's thumbnails. `app/instagram.py` turns
those into slides, and `Engine._download_slides` saves them. Video slides go through the normal video download. Single
videos and reels are still treated as ordinary videos.

Without a login, Instagram leaves out the image sizes. yt-dlp lists the images from worst to best, so the last one is
used. If a photo ever arrives small, check that order first (`_images` in `app/instagram.py`).

JPGs are saved exactly as Instagram sends them. Other image types are converted to JPG.

## Checked on live public posts, without a login (from Linux)

| Post | Result |
|---|---|
| Single photo | 1080 x 1350 JPG |
| 5 photos | All saved at 1080 x 1080; choosing slides 2 and 4 saved only those |
| 3 videos | All saved, right title and link |
| 2 photos and 2 videos | All saved, in post order |
| 7 photos and 4 videos, through the window | 9 chosen, 9 saved |
| Reel | Still an ordinary video, with its qualities |

## To check by hand

1. **A private post** you can see in your browser: it should load with your browser login. Not tested yet.
2. **A share link** (`instagram.com/share/p/...`). Only tested with a stand-in.
3. The slide picker on Windows and Mac, including scrolling a post with more than 10 slides.
4. Paste a photo post and a reel together: both should download, with every slide saved.

"""The only code that talks to the YouTube Data API v3.

Three read calls, each 1 quota unit: `channels.list` (to resolve a handle once, by hand),
`playlistItems.list` (a channel's uploads, polled by the highlights job) and `videos.list` (the
running time of up to 50 videos, so full-game uploads can be told from highlights).
`search.list` (100 units) is never used. Every call is counted, so the job can record the
day's spending.

The key comes from YOUTUBE_API_KEY and never appears in a log or an error message.
"""

import logging
import re
from dataclasses import dataclass
from datetime import datetime

import httpx

log = logging.getLogger(__name__)

API = "https://www.googleapis.com/youtube/v3"
UNIT_COST = {"channels": 1, "playlistItems": 1, "videos": 1}


class YouTubeError(RuntimeError):
    pass


@dataclass(frozen=True)
class Upload:
    video_id: str
    title: str
    published_at: datetime
    channel_title: str


@dataclass(frozen=True)
class Channel:
    handle: str
    channel_id: str
    uploads: str
    title: str
    subscribers: int
    videos: int


def iso_seconds(text: str) -> int | None:
    """'PT1H14M9S' -> 4449. None if it is not an ISO 8601 duration."""
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", text or "")
    if not m or not any(m.groups()):
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def _when(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class YouTube:
    def __init__(self, api_key: str, client: httpx.Client | None = None) -> None:
        if not api_key:
            raise YouTubeError("YOUTUBE_API_KEY is not set")
        self._key = api_key
        self._client = client or httpx.Client(timeout=20)
        self.units = 0
        self.calls = 0

    def _get(self, resource: str, **params) -> dict:
        self.calls += 1
        self.units += UNIT_COST[resource]
        try:
            r = self._client.get(f"{API}/{resource}", params={**params, "key": self._key})
        except httpx.HTTPError as exc:
            raise YouTubeError(f"{resource}: {type(exc).__name__}") from None
        if r.status_code != 200:
            reason = ""
            try:
                reason = r.json()["error"]["errors"][0]["reason"]
            except Exception:
                pass
            raise YouTubeError(f"{resource}: HTTP {r.status_code} {reason}".strip())
        return r.json()

    def channel(self, handle: str) -> Channel | None:
        """Resolve a handle (e.g. '@thepwhlofficial'). None if YouTube knows no such handle."""
        data = self._get("channels", part="snippet,contentDetails,statistics", forHandle=handle)
        items = data.get("items") or []
        if not items:
            return None
        it = items[0]
        stats = it.get("statistics", {})
        return Channel(
            handle=handle,
            channel_id=it["id"],
            uploads=it["contentDetails"]["relatedPlaylists"]["uploads"],
            title=it["snippet"]["title"],
            subscribers=int(stats.get("subscriberCount") or 0),
            videos=int(stats.get("videoCount") or 0),
        )

    def uploads(self, playlist_id: str, since: datetime, max_pages: int = 10) -> list[Upload]:
        """A channel's uploads published at or after `since`, newest first. Uploads come newest
        first, so paging stops at the first page that reaches back past `since`."""
        out: list[Upload] = []
        token = None
        for _ in range(max_pages):
            params = {"part": "snippet,contentDetails", "playlistId": playlist_id, "maxResults": 50}
            if token:
                params["pageToken"] = token
            data = self._get("playlistItems", **params)
            done = False
            for it in data.get("items", []):
                snippet = it.get("snippet", {})
                stamp = it.get("contentDetails", {}).get("videoPublishedAt") or snippet.get(
                    "publishedAt"
                )
                video_id = it.get("contentDetails", {}).get("videoId")
                if not stamp or not video_id:
                    continue  # a private or deleted video
                published = _when(stamp)
                if published < since:
                    done = True
                    continue
                out.append(
                    Upload(
                        video_id,
                        snippet.get("title", ""),
                        published,
                        snippet.get("channelTitle", ""),
                    )
                )
            token = data.get("nextPageToken")
            if done or not token:
                break
        return out

    def durations(self, video_ids: list[str]) -> dict[str, int]:
        """Running time in seconds of each video, 50 to a call. A video YouTube does not
        return (private, deleted) is left out."""
        out: dict[str, int] = {}
        for i in range(0, len(video_ids), 50):
            batch = video_ids[i : i + 50]
            data = self._get("videos", part="contentDetails", id=",".join(batch), maxResults=50)
            for it in data.get("items", []):
                seconds = iso_seconds(it.get("contentDetails", {}).get("duration", ""))
                if seconds is not None:
                    out[it["id"]] = seconds
        return out

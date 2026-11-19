import hashlib
import time

import requests
from django.conf import settings


class BunnyError(Exception):
    pass


def _headers():
    if not settings.BUNNY_API_KEY or not settings.BUNNY_LIBRARY_ID:
        raise BunnyError("Set BUNNY_LIBRARY_ID and BUNNY_API_KEY in your .env file.")
    return {
        "AccessKey": settings.BUNNY_API_KEY,
        "Accept": "application/json",
    }


def _library():
    return settings.BUNNY_LIBRARY_ID


def create_video(title):
    url = f"https://video.bunnycdn.com/library/{_library()}/videos"
    response = requests.post(url, headers={**_headers(), "Content-Type": "application/json"}, json={"title": title}, timeout=60)
    if response.status_code >= 400:
        raise BunnyError(f"Could not create Bunny video: {response.status_code} {response.text}")
    return response.json()


def upload_credentials(video_id, ttl=24 * 3600):
    """Signed credentials letting the browser upload directly to Bunny's TUS endpoint.

    Signature per https://bunny.net/docs/stream/tus-resumable-uploads:
    SHA256(library_id + api_key + expiration_time + video_id), hex digest.
    """
    library = _library()
    if not library or not settings.BUNNY_API_KEY:
        raise BunnyError("Set BUNNY_LIBRARY_ID and BUNNY_API_KEY in your .env file.")
    expiration = int(time.time()) + ttl
    signature = hashlib.sha256(
        f"{library}{settings.BUNNY_API_KEY}{expiration}{video_id}".encode()
    ).hexdigest()
    return {
        "videoId": video_id,
        "libraryId": library,
        "expirationTime": expiration,
        "signature": signature,
    }


def get_video(video_id):
    url = f"https://video.bunnycdn.com/library/{_library()}/videos/{video_id}"
    response = requests.get(url, headers=_headers(), timeout=30)
    if response.status_code >= 400:
        raise BunnyError(f"Could not fetch Bunny video: {response.status_code} {response.text}")
    return response.json()


def apply_bunny_status(movie, payload):
    movie.bunny_video_id = payload.get("guid") or movie.bunny_video_id
    if payload.get("videoLibraryId"):
        movie.bunny_library_id = str(payload["videoLibraryId"])
    status = payload.get("status")
    if status is not None:
        movie.stream_status = int(status)
    movie.encode_progress = int(payload.get("encodeProgress") or 0)
    movie.save(update_fields=["bunny_video_id", "bunny_library_id", "stream_status", "encode_progress", "updated_at"])
    return movie


def refresh_movie(movie):
    if not movie.bunny_video_id:
        return movie
    payload = get_video(movie.bunny_video_id)
    return apply_bunny_status(movie, payload)

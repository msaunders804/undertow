"""Meta's Graph API: the only code that talks to it. Posts to the Facebook Page and to the
Instagram account linked to it.

- Facebook, `FacebookPage.post_photo`: one call. Facebook fetches the picture from a public
  address of ours and publishes it on the Page with a caption (`POST /{page-id}/photos`).
- Instagram, `InstagramAccount.post_photo`: Instagram fetches the picture (JPEG only) into a
  "container" (`POST /{ig-user-id}/media`), we wait until it is ready, then publish it
  (`POST /{ig-user-id}/media_publish`). The same Page access token works for both, once it
  carries `instagram_basic` and `instagram_content_publish`.

The token travels in the request body or a header, never in the address, so it cannot end up in
a log line. The job takes a `Page` by interface, so tests use a fake and never touch the network.
"""

import time
from collections.abc import Callable
from typing import Protocol

import httpx

GRAPH_URL = "https://graph.facebook.com/v27.0"
TOKEN_ERROR = 190  # "Invalid OAuth 2.0 Access Token": expired, revoked, or mistyped
PERMISSION_ERRORS = (10, 200, 283)  # the token is real but may not post to this Page
READY_CHECKS = 10  # Instagram: how many times to ask whether the picture is ready
READY_WAIT = 3.0  # seconds between those checks


class FacebookError(Exception):
    """A post that Meta refused or that never reached it. `needs_owner` is true when retrying
    cannot help until someone fixes the token or its permissions."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code

    @property
    def needs_owner(self) -> bool:
        return self.code == TOKEN_ERROR or self.code in PERMISSION_ERRORS


class Page(Protocol):
    def post_photo(self, image_url: str, caption: str) -> str:
        """Publish one photo post; returns Meta's id for the post."""


def _call(
    client: httpx.Client,
    method: str,
    path: str,
    token: str,
    data: dict | None = None,
    params: dict | None = None,
) -> dict:
    """One Graph API request, its errors turned into `FacebookError`."""
    try:
        if method == "POST":
            body = {**(data or {}), "access_token": token}
            response = client.post(f"{GRAPH_URL}/{path}", data=body)
        else:
            response = client.get(
                f"{GRAPH_URL}/{path}", params=params, headers={"Authorization": f"Bearer {token}"}
            )
    except httpx.HTTPError as exc:
        # The exception text can carry the request; say only what kind of failure it was.
        raise FacebookError(f"could not reach Meta ({type(exc).__name__})") from None
    try:
        body = response.json()
    except ValueError:
        body = {}
    body = body if isinstance(body, dict) else {}
    error = body.get("error")
    if error or response.status_code >= 400:
        error = error if isinstance(error, dict) else {}
        message = str(error.get("message") or f"HTTP {response.status_code}")
        code = error.get("code")
        raise FacebookError(message, code if isinstance(code, int) else None)
    return body


class _Client:
    def __init__(self, token: str, client: httpx.Client | None) -> None:
        self._token = token
        self._client = client

    def _with_client(self, work: Callable[[httpx.Client], str]) -> str:
        client = self._client or httpx.Client(timeout=30)
        try:
            return work(client)
        finally:
            if self._client is None:
                client.close()


class FacebookPage(_Client):
    def __init__(self, page_id: str, token: str, client: httpx.Client | None = None) -> None:
        super().__init__(token, client)
        self.page_id = page_id

    def post_photo(self, image_url: str, caption: str) -> str:
        def work(client: httpx.Client) -> str:
            body = _call(
                client,
                "POST",
                f"{self.page_id}/photos",
                self._token,
                {"url": image_url, "caption": caption},
            )
            post_id = body.get("post_id") or body.get("id")
            if not post_id:
                raise FacebookError("Facebook answered without a post id")
            return str(post_id)

        return self._with_client(work)


class InstagramAccount(_Client):
    def __init__(
        self,
        user_id: str,
        token: str,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        super().__init__(token, client)
        self.user_id = user_id
        self._sleep = sleep

    def post_photo(self, image_url: str, caption: str) -> str:
        def work(client: httpx.Client) -> str:
            made = _call(
                client,
                "POST",
                f"{self.user_id}/media",
                self._token,
                {"image_url": image_url, "caption": caption},
            )
            container = made.get("id")
            if not container:
                raise FacebookError("Instagram answered without a container id")
            for check in range(READY_CHECKS):
                status = _call(
                    client, "GET", str(container), self._token, params={"fields": "status_code"}
                ).get("status_code")
                if status == "FINISHED":
                    break
                if status in ("ERROR", "EXPIRED"):
                    raise FacebookError(f"Instagram could not prepare the picture ({status})")
                if check < READY_CHECKS - 1:
                    self._sleep(READY_WAIT)
            else:
                raise FacebookError("Instagram was still preparing the picture; try again later")
            done = _call(
                client,
                "POST",
                f"{self.user_id}/media_publish",
                self._token,
                {"creation_id": str(container)},
            )
            if not done.get("id"):
                raise FacebookError("Instagram answered without a post id")
            return str(done["id"])

        return self._with_client(work)

"""GitHub App client: who a user is, which repos they can push to, opening PRs.

Two kinds of credential, kept apart:

  * **User token** (OAuth code exchange). Used once, right after the user
    connects, to list the repos that *both* they and the App can reach, then
    revoked. GitHub also puts an ``installation_id`` in the redirect URL; it is
    ignored, because anyone can edit a URL and claim someone else's.
  * **Installation token** (signed with the App's private key). Minted per job,
    limited to one repository, expires within the hour, never stored or logged.
"""
from __future__ import annotations

import base64
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import httpx
import jwt

from settings import Settings, get_settings

API = "https://api.github.com"
WEB = "https://github.com"
STATE_TTL_S = 600
STATE_AUDIENCE = "github-connect"
PAGE_SIZE = 100
MAX_PAGES = 10
MAX_TARBALL_BYTES = 50 * 1024 * 1024
WRITE_PERMISSIONS = {"contents": "write", "pull_requests": "write", "metadata": "read"}


class GitHubError(Exception):
    """A GitHub call failed. The message is safe to show to the user."""


@dataclass(frozen=True)
class RepoGrant:
    repo_id: int
    installation_id: int
    full_name: str
    private: bool


@dataclass(frozen=True)
class Connection:
    github_user_id: int
    login: str
    repos: list[RepoGrant]


@dataclass(frozen=True)
class TreeEntry:
    sha: str
    mode: str


@dataclass(frozen=True)
class FileChange:
    path: str
    content: str
    mode: str = "100644"


async def _call(cx: httpx.AsyncClient, method: str, url: str, **kw: Any) -> httpx.Response:
    try:
        r = await cx.request(method, url, **kw)
    except httpx.HTTPError as e:
        raise GitHubError(f"could not reach GitHub ({type(e).__name__})") from e
    if r.status_code >= 400:
        raise _error(r)
    return r


class GitHubStatusError(GitHubError):
    def __init__(self, status: int, message: str):
        super().__init__(f"GitHub returned {status}: {message}")
        self.status = status


def _error(r: httpx.Response) -> GitHubStatusError:
    try:
        body = r.json()
        details = [str(e.get("message") or e) if isinstance(e, dict) else str(e)
                   for e in body.get("errors") or []]
        message = "; ".join([str(body.get("message") or ""), *details])
    except (ValueError, AttributeError):
        message = r.reason_phrase
    return GitHubStatusError(r.status_code, message[:300])


async def _pages(cx: httpx.AsyncClient, url: str, key: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        r = await _call(cx, "GET", url, params={"per_page": PAGE_SIZE, "page": page})
        rows = r.json()[key]
        out.extend(rows)
        if len(rows) < PAGE_SIZE:
            break
    return out


class GitHubApp:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._s = settings
        self._transport = transport

    def _client(self, token: str | None = None) -> httpx.AsyncClient:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "cortexa"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return httpx.AsyncClient(
            base_url=API, headers=headers, timeout=30.0, transport=self._transport
        )

    # ── connecting a user ──
    @property
    def install_url(self) -> str:
        return f"{WEB}/apps/{self._s.github_app_slug}/installations/new"

    def authorize_url(self, *, user_id: str, project_id: str) -> str:
        """GitHub consent URL. The signed state ties the callback to this user,
        so nobody can be tricked into attaching someone else's GitHub account."""
        state = jwt.encode(
            {
                "sub": user_id,
                "project": project_id,
                "aud": STATE_AUDIENCE,
                "exp": int(time.time()) + STATE_TTL_S,
            },
            self._s.github_client_secret,
            algorithm="HS256",
        )
        params = {
            "client_id": self._s.github_client_id,
            "redirect_uri": self._s.github_callback_url,
            "state": state,
        }
        return f"{WEB}/login/oauth/authorize?{urlencode(params)}"

    def read_state(self, state: str, *, user_id: str) -> str:
        """Return the project id from a state we issued to this user."""
        try:
            claims = jwt.decode(
                state,
                self._s.github_client_secret,
                algorithms=["HS256"],
                audience=STATE_AUDIENCE,
                options={"require": ["exp", "sub", "project"]},
            )
        except jwt.PyJWTError as e:
            raise GitHubError("this GitHub link expired or is invalid; connect again") from e
        if claims["sub"] != user_id:
            raise GitHubError("this GitHub link was started by a different user")
        return claims["project"]

    async def connect(self, code: str) -> Connection:
        """Exchange an OAuth code for the caller's identity and pushable repos."""
        token = await self._exchange_code(code)
        try:
            async with self._client(token) as cx:
                me = (await _call(cx, "GET", "/user")).json()
                repos: list[RepoGrant] = []
                for inst in await _pages(cx, "/user/installations", "installations"):
                    url = f"/user/installations/{inst['id']}/repositories"
                    for r in await _pages(cx, url, "repositories"):
                        if r.get("archived") or not (r.get("permissions") or {}).get("push"):
                            continue
                        repos.append(
                            RepoGrant(
                                repo_id=r["id"],
                                installation_id=inst["id"],
                                full_name=r["full_name"],
                                private=bool(r["private"]),
                            )
                        )
        finally:
            await self._revoke_user_token(token)
        return Connection(github_user_id=me["id"], login=me["login"], repos=repos)

    async def _exchange_code(self, code: str) -> str:
        async with self._client() as cx:
            r = await _call(
                cx,
                "POST",
                f"{WEB}/login/oauth/access_token",
                data={
                    "client_id": self._s.github_client_id,
                    "client_secret": self._s.github_client_secret,
                    "code": code,
                    "redirect_uri": self._s.github_callback_url,
                },
                headers={"Accept": "application/json"},
            )
        token = r.json().get("access_token")  # GitHub reports a bad code as 200 + error
        if not token:
            raise GitHubError("GitHub rejected the sign-in code; connect again")
        return token

    async def _revoke_user_token(self, token: str) -> None:
        """Best effort: the token is never stored, and expires by itself."""
        try:
            async with self._client() as cx:
                await cx.request(
                    "DELETE",
                    f"/applications/{self._s.github_client_id}/token",
                    auth=(self._s.github_client_id or "", self._s.github_client_secret or ""),
                    json={"access_token": token},
                )
        except httpx.HTTPError:
            pass

    # ── acting on a repo ──
    def _app_jwt(self) -> str:
        now = int(time.time())
        key = (self._s.github_private_key or "").replace("\\n", "\n")
        # Backdated a minute for clock drift; GitHub caps the lifetime at 10 min.
        return jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": self._s.github_app_id},
            key,
            algorithm="RS256",
        )

    @asynccontextmanager
    async def repo(self, *, installation_id: int, repo_id: int) -> AsyncIterator[Repo]:
        """Open a session on one repository with a token limited to it."""
        async with self._client(self._app_jwt()) as cx:
            r = await _call(
                cx,
                "POST",
                f"/app/installations/{installation_id}/access_tokens",
                json={"repository_ids": [repo_id], "permissions": WRITE_PERMISSIONS},
            )
        async with self._client(r.json()["token"]) as cx:
            # By id, so a renamed or transferred repo still resolves.
            info = (await _call(cx, "GET", f"/repositories/{repo_id}")).json()
            yield Repo(cx, info["full_name"], info["default_branch"], private=bool(info["private"]))


class Repo:
    """One repository, through an installation token scoped to it."""

    def __init__(
        self, cx: httpx.AsyncClient, full_name: str, default_branch: str, *, private: bool
    ):
        self._cx = cx
        self.full_name = full_name
        self.default_branch = default_branch
        self.private = private
        self._base = f"/repos/{full_name}"

    async def user_can_push(self, *, login: str, github_user_id: int) -> bool:
        try:
            r = await _call(
                self._cx, "GET", f"{self._base}/collaborators/{quote(login)}/permission"
            )
        except GitHubStatusError as e:
            if e.status == 404:
                return False
            raise
        body = r.json()
        # Logins can be renamed and then taken by someone else; ids can't.
        same_person = (body.get("user") or {}).get("id") == github_user_id
        return same_person and body.get("permission") in ("admin", "write")

    async def head(self) -> tuple[str, str]:
        """(commit sha, tree sha) at the tip of the default branch."""
        r = await _call(self._cx, "GET", f"{self._base}/commits/{quote(self.default_branch, safe='')}")
        body = r.json()
        return body["sha"], body["commit"]["tree"]["sha"]

    async def tree(self, tree_sha: str) -> dict[str, TreeEntry]:
        r = await _call(self._cx, "GET", f"{self._base}/git/trees/{tree_sha}", params={"recursive": "1"})
        body = r.json()
        if body.get("truncated"):
            raise GitHubError("this repository has too many files for an automatic fix")
        return {e["path"]: TreeEntry(e["sha"], e["mode"]) for e in body["tree"] if e["type"] == "blob"}

    async def tarball(self, commit_sha: str) -> bytes:
        buf = bytearray()
        url = f"{self._base}/tarball/{commit_sha}"
        try:
            async with self._cx.stream("GET", url, follow_redirects=True) as r:
                if r.status_code >= 400:
                    await r.aread()
                    raise _error(r)
                async for chunk in r.aiter_bytes():
                    buf += chunk
                    if len(buf) > MAX_TARBALL_BYTES:
                        raise GitHubError("this repository is too large for an automatic fix")
        except httpx.HTTPError as e:
            raise GitHubError(f"could not download the repository ({type(e).__name__})") from e
        return bytes(buf)

    async def find_pr(self, branch: str) -> str | None:
        owner = self.full_name.split("/")[0]
        r = await _call(
            self._cx, "GET", f"{self._base}/pulls", params={"head": f"{owner}:{branch}", "state": "all"}
        )
        rows = r.json()
        return rows[0]["html_url"] if rows else None

    async def open_draft_pr(
        self,
        *,
        commit_sha: str,
        tree_sha: str,
        branch: str,
        changes: list[FileChange],
        title: str,
        body: str,
    ) -> str:
        """Commit ``changes`` on top of ``commit_sha`` and open a draft PR."""
        entries = []
        for c in changes:
            blob = await _call(
                self._cx,
                "POST",
                f"{self._base}/git/blobs",
                json={"content": base64.b64encode(c.content.encode()).decode(), "encoding": "base64"},
            )
            entries.append({"path": c.path, "mode": c.mode, "type": "blob", "sha": blob.json()["sha"]})
        tree = await _call(
            self._cx, "POST", f"{self._base}/git/trees", json={"base_tree": tree_sha, "tree": entries}
        )
        commit = await _call(
            self._cx,
            "POST",
            f"{self._base}/git/commits",
            json={"message": title, "tree": tree.json()["sha"], "parents": [commit_sha]},
        )
        await self._point_branch(branch, commit.json()["sha"])
        pr = {"title": title, "body": body, "head": branch, "base": self.default_branch}
        try:
            r = await _call(self._cx, "POST", f"{self._base}/pulls", json={**pr, "draft": True})
        except GitHubStatusError as e:
            # Private repos on free plans have no drafts. A normal PR still
            # needs a person to merge it.
            if e.status != 422 or "draft" not in str(e).lower():
                raise
            r = await _call(
                self._cx, "POST", f"{self._base}/pulls", json={**pr, "title": f"[Draft] {title}"}
            )
        return r.json()["html_url"]

    async def _point_branch(self, branch: str, sha: str) -> None:
        try:
            await _call(
                self._cx,
                "POST",
                f"{self._base}/git/refs",
                json={"ref": f"refs/heads/{branch}", "sha": sha},
            )
        except GitHubStatusError as e:
            if e.status != 422 or "already exists" not in str(e).lower():
                raise
            # Left by an earlier attempt at this same action that died before
            # its PR was opened (branch names contain the action id).
            await _call(
                self._cx,
                "PATCH",
                f"{self._base}/git/refs/heads/{branch}",
                json={"sha": sha, "force": True},
            )


def get_github_app() -> GitHubApp | None:
    """FastAPI dependency; None when the App isn't configured."""
    settings = get_settings()
    return GitHubApp(settings) if settings.github_configured else None

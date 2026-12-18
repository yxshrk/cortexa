"""Fake GitHub and Claude servers, at the HTTP layer.

The real client code and the real Anthropic SDK run against these, so the tests
also cover what goes over the wire.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import tarfile
from typing import Any
from urllib.parse import parse_qs

import anthropic
import httpx
import httpx2
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from services.github_app import GitHubApp
from settings import Settings

PRIVATE_KEY = (
    rsa.generate_private_key(public_exponent=65537, key_size=2048)
    .private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    .decode()
)


def github_settings() -> Settings:
    return Settings(
        GITHUB_APP_ID="1",
        GITHUB_APP_SLUG="cortexa-test",
        GITHUB_CLIENT_ID="cid",
        GITHUB_CLIENT_SECRET="client-secret-that-is-long-enough",
        GITHUB_PRIVATE_KEY=PRIVATE_KEY.replace("\n", "\\n"),
    )


def blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def make_tarball(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for path, data in files.items():
            info = tarfile.TarInfo(f"acme-web-abc/{path}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeGitHub:
    """One App installation (7) with one repo (42, acme/web), user octocat (99)."""

    def __init__(self, files: dict[str, str]):
        self.files = {p: c.encode() for p, c in files.items()}
        self.permission = "write"
        self.permission_user_id = 99
        self.drafts_allowed = True
        self.private = True
        self.user_repos = [self._repo(42, "acme/web", push=True)]
        self.branches: dict[str, str] = {}
        self.pulls: list[dict[str, Any]] = []
        self.blobs: dict[str, str] = {}
        self.committed: dict[str, str] = {}
        self.token_request: dict[str, Any] | None = None
        self.revoked: list[str] = []
        self.log: list[tuple[str, str, str]] = []  # (method, path, authorization)

    @staticmethod
    def _repo(id: int, full_name: str, *, push: bool, archived: bool = False) -> dict[str, Any]:
        return {"id": id, "full_name": full_name, "private": True,
                "archived": archived, "permissions": {"push": push}}

    def app(self) -> GitHubApp:
        return GitHubApp(github_settings(), transport=httpx.MockTransport(self.handle))

    def writes(self) -> list[str]:
        return [p for m, p, _ in self.log if m in ("POST", "PATCH") and p.startswith("/repos/")]

    def handle(self, req: httpx.Request) -> httpx.Response:
        path, auth = req.url.path, req.headers.get("Authorization", "")
        self.log.append((req.method, path, auth))
        body = json.loads(req.content) if req.headers.get("content-type") == "application/json" else {}
        ok = httpx.Response

        if path == "/login/oauth/access_token":
            good = parse_qs(req.content.decode())["code"] == ["good"]
            return ok(200, json={"access_token": "user-tok"} if good else {"error": "bad_verification_code"})
        if path == "/applications/cid/token" and req.method == "DELETE":
            self.revoked.append(body["access_token"])
            return ok(204)
        if path.startswith("/user"):
            assert auth == "Bearer user-tok"
            if path == "/user":
                return ok(200, json={"id": 99, "login": "octocat"})
            if path == "/user/installations":
                return ok(200, json={"installations": [{"id": 7}]})
            return ok(200, json={"repositories": self.user_repos})
        if path == "/app/installations/7/access_tokens":
            assert auth.startswith("Bearer ey")
            self.token_request = body
            return ok(201, json={"token": "inst-tok"})

        # codeload is another host: the token must not follow the redirect there.
        if req.url.host == "codeload.github.com":
            assert not auth
            return ok(200, content=make_tarball(self.files))
        assert auth == "Bearer inst-tok", (req.method, path, auth)
        if path == "/repositories/42":
            return ok(200, json={"full_name": "acme/web", "default_branch": "main", "private": self.private})
        rest = path.removeprefix("/repos/acme/web")
        if rest == "/collaborators/octocat/permission":
            return ok(200, json={"permission": self.permission, "user": {"id": self.permission_user_id}})
        if rest == "/commits/main":
            return ok(200, json={"sha": "c0", "commit": {"tree": {"sha": "t0"}}})
        if rest == "/git/trees/t0":
            tree = [{"path": p, "type": "blob", "mode": "100755" if p.endswith(".sh") else "100644",
                     "sha": blob_sha(c)} for p, c in self.files.items()]
            return ok(200, json={"tree": tree, "truncated": False})
        if rest == "/tarball/c0":
            return ok(302, headers={"Location": "https://codeload.github.com/acme/web/c0"})
        if rest == "/pulls" and req.method == "GET":
            head = req.url.params["head"].removeprefix("acme:")
            return ok(200, json=[p for p in self.pulls if p["head"] == head])
        if rest == "/git/blobs":
            content = base64.b64decode(body["content"])
            self.blobs[blob_sha(content)] = content.decode()
            return ok(201, json={"sha": blob_sha(content)})
        if rest == "/git/trees":
            assert body["base_tree"] == "t0"
            self.committed = {e["path"]: self.blobs[e["sha"]] for e in body["tree"]}
            self.modes = {e["path"]: e["mode"] for e in body["tree"]}
            return ok(201, json={"sha": "t1"})
        if rest == "/git/commits":
            assert body["tree"] == "t1" and body["parents"] == ["c0"]
            return ok(201, json={"sha": "c1"})
        if rest == "/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            if name in self.branches:
                return ok(422, json={"message": "Reference already exists"})
            self.branches[name] = body["sha"]
            return ok(201, json={})
        if m := re.fullmatch(r"/git/refs/heads/(.+)", rest):
            self.branches[m[1]] = body["sha"]
            return ok(200, json={})
        if rest == "/pulls":
            if body.get("draft") and not self.drafts_allowed:
                return ok(422, json={"message": "Draft pull requests are not supported in this repository."})
            pr = {**body, "html_url": f"https://github.com/acme/web/pull/{len(self.pulls) + 1}"}
            self.pulls.append(pr)
            return ok(201, json=pr)
        raise AssertionError(f"unexpected GitHub call {req.method} {req.url}")


class FakeClaude:
    """Replays scripted turns. Each turn is a list of (tool, input) calls, a
    string (text only), or an int (HTTP error status). A call named "fallback"
    marks the point where another model took over."""

    def __init__(self, *turns: Any, stop_reason: str | None = None):
        self.turns = list(turns)
        self.stop_reason = stop_reason
        self.requests: list[dict[str, Any]] = []
        self.headers: list[httpx2.Headers] = []

    def client(self) -> anthropic.AsyncAnthropic:
        transport = httpx2.MockTransport(self.handle)
        return anthropic.AsyncAnthropic(
            api_key="sk-ant-test",
            max_retries=0,
            http_client=anthropic.DefaultAsyncHttpxClient(transport=transport),
        )

    def tool_results(self, request: int) -> list[dict[str, Any]]:
        return self.requests[request]["messages"][-1]["content"]

    def handle(self, req: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(req.content))
        self.headers.append(req.headers)
        turn = self.turns.pop(0) if len(self.turns) > 1 else self.turns[0]
        if isinstance(turn, int):
            return httpx2.Response(turn, json={"type": "error", "error": {"type": "x", "message": "no"}})
        n = len(self.requests)
        blocks: list[tuple[dict, dict]] = [
            ({"type": "thinking", "thinking": "", "signature": ""},
             {"type": "signature_delta", "signature": f"sig{n}"}),
        ]
        if isinstance(turn, str):
            blocks.append(({"type": "text", "text": ""}, {"type": "text_delta", "text": turn}))
        else:
            blocks += [
                ({"type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": args}, {})
                if name == "fallback" else
                ({"type": "tool_use", "id": f"toolu_{n}_{i}", "name": name, "input": {}},
                 {"type": "input_json_delta", "partial_json": json.dumps(args)})
                for i, (name, args) in enumerate(turn)
            ]
        stop = self.stop_reason or ("end_turn" if isinstance(turn, str) else "tool_use")
        events: list[dict[str, Any]] = [
            {"type": "message_start", "message": {
                "id": f"msg_{n}", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 1, "output_tokens": 1}}},
        ]
        for i, (start, delta) in enumerate(blocks):
            events += [{"type": "content_block_start", "index": i, "content_block": start},
                       *([{"type": "content_block_delta", "index": i, "delta": delta}] if delta else []),
                       {"type": "content_block_stop", "index": i}]
        events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
                    "usage": {"output_tokens": 5}}, {"type": "message_stop"}]
        sse = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=sse.encode())

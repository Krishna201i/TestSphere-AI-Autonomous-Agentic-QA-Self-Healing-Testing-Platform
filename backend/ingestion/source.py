"""
ingestion/source.py
===================
Resolve an ingestion source (Git URL or local path) to a directory.

Safety:
- Git URLs must be ``https://`` on an allowed host (GitHub, GitLab, Bitbucket by
  default) — no ``file://``, ``ssh``, ``ext::`` or internal hosts, so a request
  cannot make the server read local repositories or reach internal services.
- Clones are shallow, time- and size-limited, run with hooks and credential
  prompts disabled, and land in a dedicated workspace directory.
- Local paths are only accepted when explicitly enabled (development).
- Private repositories: a ``GitAuth`` (user name + token) is sent as an
  ``Authorization`` header scoped to that one host (``http.<url>.extraHeader``,
  passed through the environment).  The token is never part of the URL, so it
  is not written to ``.git/config``, shown in errors or sent after a redirect
  to another host.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_GIT_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
CLONE_TIMEOUT_S = max(10, int(os.getenv("INGEST_CLONE_TIMEOUT", "120")))
# A checkout larger than this is deleted and refused, so one repository cannot fill the disk
MAX_REPO_MB = max(1, int(os.getenv("INGEST_MAX_REPO_MB", "500")))


class SourceError(ValueError):
    """The source cannot be ingested (invalid, not allowed, or fetch failed)."""


@dataclass(frozen=True)
class GitAuth:
    """Credentials for one Git host: an access token and the user name the host expects."""

    username: str
    token: str

    def __repr__(self) -> str:  # never print the token
        return f"GitAuth(username={self.username!r}, token='…')"


def git_env(url: str, auth: GitAuth | None) -> dict[str, str]:
    """Environment for a git command on *url*: no prompts, and *auth* for that host only."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "echo", "GCM_INTERACTIVE": "never"}
    if auth:
        parts = urlsplit(url)
        basic = base64.b64encode(f"{auth.username}:{auth.token}".encode()).decode()
        env.update(GIT_CONFIG_COUNT="2",
                   GIT_CONFIG_KEY_0=f"http.{parts.scheme}://{parts.netloc}/.extraHeader",
                   GIT_CONFIG_VALUE_0=f"Authorization: Basic {basic}",
                   GIT_CONFIG_KEY_1="credential.helper", GIT_CONFIG_VALUE_1="")
    return env


_AUTH_FAILED = re.compile(r"authentication failed|could not read username|repository not found|"
                          r"403|401|terminal prompts disabled|access denied|not found", re.IGNORECASE)


def _clone_error(detail: str, auth: GitAuth | None, host: str) -> str:
    if not _AUTH_FAILED.search(detail):
        return f"Clone failed: {detail}"
    if auth:
        return (f"Clone failed: {host} refused the saved credentials ({detail}). The token may have expired or "
                "been revoked, or cannot read this repository: reconnect in Profile → Integrations with a token "
                "that has read access (GitHub: Contents read). A fine-grained GitHub token only reaches your own "
                "or your organisations' repositories; for one owned by another account, use a classic token "
                "with the repo scope.")
    return (f"Clone failed: {detail}. The repository is private or does not exist, and this TestSphere account "
            f"has no credentials for {host}. Connect GitHub in Profile → Integrations (each sign-in method is a "
            f"separate account), or add a Git credential for {host}.")


def is_git_url(source: str) -> bool:
    return source.strip().lower().startswith(("http://", "https://", "git@", "ssh://", "git://", "file://"))


def repo_name(source: str) -> str:
    if is_git_url(source):
        path = urlsplit(source.strip()).path.rstrip("/")
        return re.sub(r"\.git$", "", path.rsplit("/", 1)[-1]) or "repository"
    return Path(source).resolve().name


def validate_git_url(url: str, allowed_hosts: frozenset[str] = DEFAULT_GIT_HOSTS) -> str:
    url = url.strip()
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise SourceError("Only https:// Git URLs are supported (e.g. https://github.com/owner/repo).")
    host = (parts.hostname or "").lower()
    if host not in allowed_hosts:
        raise SourceError(f"Git host {host or '?'} is not allowed ({', '.join(sorted(allowed_hosts))}).")
    if parts.username or parts.password:
        raise SourceError("Do not put credentials in the URL; only public repositories are supported.")
    if not re.fullmatch(r"/[\w.-]+/[\w.-]+(?:\.git)?/?", parts.path) or any(
            set(seg) == {"."} for seg in parts.path.strip("/").split("/")):
        raise SourceError("Expected a repository URL like https://github.com/owner/repo.")
    return url


def _remove_tree(path: Path) -> bool:
    """Delete *path*, including git's read-only object files on Windows."""
    def make_writable_and_retry(func, target, _exc):
        os.chmod(target, stat.S_IWRITE)
        func(target)

    if path.exists():
        shutil.rmtree(path, onerror=make_writable_and_retry)
    return not path.exists()


def discard_checkout(path: Path) -> None:
    """Delete a clone once it has been analyzed (best effort: a leftover is not an error)."""
    with contextlib.suppress(OSError):
        _remove_tree(path)


def _size_bytes(path: Path, stop_above: float = float("inf")) -> int:
    """Bytes of the files under *path* (links not followed), counting stops once over *stop_above*."""
    total, folders = 0, [path]
    while folders and total <= stop_above:
        try:
            entries = list(os.scandir(folders.pop()))
        except OSError:  # vanished or not created yet while git writes
            continue
        for entry in entries:
            with contextlib.suppress(OSError):
                if entry.is_dir(follow_symlinks=False):
                    folders.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    total += entry.stat(follow_symlinks=False).st_size
    return total


class _TooLarge(Exception):
    pass


WATCH_INTERVAL_S = 1.0


def _git(cmd: list[str], *, env: dict[str, str], timeout: float, watch: Path, max_bytes: int,
         ) -> subprocess.CompletedProcess:
    """Run *cmd*, killing it once *watch* holds more than *max_bytes* (measured
    every WATCH_INTERVAL_S while git writes) or after *timeout* seconds.  The
    disk limit is enforced during the clone, not after it: a huge repository
    never fills the disk first.  Raises TimeoutExpired or _TooLarge."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(cmd, stdout=out, stderr=err, env=env)
        deadline = time.monotonic() + timeout
        try:
            while True:
                try:
                    proc.wait(timeout=WATCH_INTERVAL_S)
                    break
                except subprocess.TimeoutExpired:
                    pass
                if time.monotonic() > deadline:
                    raise subprocess.TimeoutExpired(cmd, timeout)
                if _size_bytes(watch, stop_above=max_bytes) > max_bytes:
                    raise _TooLarge
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        out.seek(0)
        err.seek(0)
        return subprocess.CompletedProcess(cmd, proc.returncode, out.read().decode("utf-8", "replace"),
                                           err.read().decode("utf-8", "replace"))


def clone(url: str, workspace: Path, allowed_hosts: frozenset[str] = DEFAULT_GIT_HOSTS,
          auth: GitAuth | None = None) -> Path:
    """Shallow-clone *url* into *workspace* and return the checkout directory."""
    url = validate_git_url(url, allowed_hosts)
    workspace.mkdir(parents=True, exist_ok=True)
    # A private checkout gets its own folder per credential, never one shared with other users
    key = url + (f"|{auth.username}|{hashlib.sha256(auth.token.encode()).hexdigest()}" if auth else "")
    target = workspace / f"{repo_name(url)}-{hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()[:8]}"  # nosemgrep: insecure-hash-algorithm-sha1 - folder name, not security
    try:
        removed = _remove_tree(target)  # re-ingest: start from a fresh checkout
    except OSError:
        removed = False
    if not removed:  # e.g. a file is locked by another process
        target = target.with_name(f"{target.name}-{int(time.time())}")

    env = git_env(url, auth)
    cmd = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.longpaths=true", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
           "clone", "--depth", "1", "--single-branch", "--no-tags", url, str(target)]
    try:
        result = _git(cmd, env=env, timeout=CLONE_TIMEOUT_S, watch=target, max_bytes=MAX_REPO_MB * 1_048_576)
    except FileNotFoundError as exc:
        raise SourceError("git is not installed on the server.") from exc
    except subprocess.TimeoutExpired as exc:
        _remove_tree(target)
        raise SourceError(f"Clone timed out after {CLONE_TIMEOUT_S}s.") from exc
    except _TooLarge as exc:
        _remove_tree(target)
        raise SourceError(f"The repository is more than this server's {MAX_REPO_MB} MB limit "
                          "(INGEST_MAX_REPO_MB): the clone was stopped there.") from exc
    if result.returncode != 0:
        _remove_tree(target)
        detail = (result.stderr.strip().splitlines() or ["unknown error"])[-1]
        if auth:
            detail = detail.replace(auth.token, "…")
        raise SourceError(_clone_error(detail, auth, urlsplit(url).hostname or "the host"))
    if (size := _size_bytes(target)) > MAX_REPO_MB * 1_048_576:  # grew in the last moment before git exited
        _remove_tree(target)
        raise SourceError(f"The repository is {size / 1_048_576:.0f} MB, more than this server's {MAX_REPO_MB} MB "
                          "limit (INGEST_MAX_REPO_MB).")
    return target


def resolve_local(path: str) -> Path:
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        raise SourceError(f"Folder not found: {p}")
    return p

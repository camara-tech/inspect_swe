"""Binary download and installation for the Devin CLI agent."""

import gzip
import json
import tarfile
from io import BytesIO
from pathlib import Path
from typing import Any, Literal, cast

from .._util.agentbinary import AgentBinarySource, AgentBinaryVersion
from .._util.appdirs import package_cache_dir
from .._util.download import download_text_file
from .._util.sandbox import SandboxPlatform

# Devin CLI CDN manifest endpoint (always points to the latest promoted version).
_MANIFEST_BASE_URL = "https://static.devin.ai/cli"


def devin_cli_binary_source() -> AgentBinarySource:
    """Return an AgentBinarySource for the Devin CLI binary."""
    cached_binary_dir = package_cache_dir("devin-cli-downloads")

    async def resolve_version(
        version: Literal["stable", "latest"] | str,
        platform: SandboxPlatform,
    ) -> AgentBinaryVersion:
        # "stable" and "latest" both resolve via the canonical "current" manifest.
        manifest = await _fetch_manifest(
            None if version in ("stable", "latest") else version
        )
        target = _platform_to_devin_target(platform)
        platforms: dict[str, Any] = manifest.get("platforms", {})
        entry = platforms.get(target)
        if entry is None:
            raise RuntimeError(
                f"No Devin CLI release found for platform {platform!r} "
                f"(target {target!r})"
            )
        resolved_version: str = manifest["version"]
        checksum: str = entry["sha256"]
        url: str = entry["url"]
        return AgentBinaryVersion(resolved_version, checksum, url)

    def cached_binary_path(version: str, platform: SandboxPlatform) -> Path:
        return cached_binary_dir / f"devin-{version}-{platform}"

    def list_cached_binaries() -> list[Path]:
        return list(cached_binary_dir.glob("devin-*"))

    return AgentBinarySource(
        agent="devin cli",
        binary="devin",
        resolve_version=resolve_version,
        cached_binary_path=cached_binary_path,
        list_cached_binaries=list_cached_binaries,
        post_download=_extract_devin_binary,
        post_install=None,
    )


def _platform_to_devin_target(platform: SandboxPlatform) -> str:
    """Map a SandboxPlatform to the Devin CLI platform target string.

    The Devin CDN manifest uses Rust target triples as keys.
    Both glibc and musl sandbox platforms are mapped to the appropriate
    Linux target (the musl variant shares the same binary as the glibc one
    in the Devin release manifest).
    """
    platform_map: dict[SandboxPlatform, str] = {
        "linux-x64": "x86_64-unknown-linux",
        "linux-x64-musl": "x86_64-unknown-linux-musl",
        "linux-arm64": "aarch64-unknown-linux",
        "linux-arm64-musl": "aarch64-unknown-linux-musl",
    }
    if platform not in platform_map:
        raise ValueError(f"Unsupported sandbox platform for Devin CLI: {platform!r}")
    return platform_map[platform]


def _extract_devin_binary(tarball_bytes: bytes) -> bytes:
    """Extract the ``devin`` binary from the downloaded tar.gz bundle.

    The tarball may have a top-level directory prefix (e.g.
    ``devin-2026.x.y-z-x86_64-unknown-linux/bin/devin``) or the files
    may be at the root (``bin/devin``).  We search for the first member
    whose path ends with ``bin/devin``.
    """
    with BytesIO(tarball_bytes) as buf:
        with gzip.open(buf, "rb") as gz:
            with tarfile.open(fileobj=cast(Any, gz), mode="r") as tar:
                for member in tar.getmembers():
                    name = member.name
                    if name == "bin/devin" or name.endswith("/bin/devin"):
                        extracted = tar.extractfile(member)
                        if extracted is not None:
                            result: bytes = extracted.read()
                            return result
    raise ValueError(
        "Could not locate the 'bin/devin' entry in the downloaded tarball."
    )


async def _fetch_manifest(version: str | None = None) -> dict[str, Any]:
    """Fetch the Devin CLI release manifest from the CDN.

    Args:
        version: Specific version string (e.g. ``"2026.5.6-12"``).
            Pass ``None`` to fetch the latest promoted version.
    """
    path = version if version is not None else "current"
    url = f"{_MANIFEST_BASE_URL}/{path}/manifest.json"
    manifest_json = await download_text_file(url)
    result: dict[str, Any] = json.loads(manifest_json)
    return result

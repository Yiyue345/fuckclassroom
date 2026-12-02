"""Generate a Tauri v2 latest.json from an already signed release artifact."""

from __future__ import annotations

import argparse
import base64
import calendar
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


_NUMBER = r"(?:0|[1-9][0-9]*)"
_PRERELEASE = rf"(?:{_NUMBER}|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_SEMVER = re.compile(
    rf"{_NUMBER}\.{_NUMBER}\.{_NUMBER}"
    rf"(?:-{_PRERELEASE}(?:\.{_PRERELEASE})*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_RFC3339 = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt](?:[01][0-9]|2[0-3]):[0-5][0-9]:([0-5][0-9]|60)(?:\.[0-9]+)?"
    r"(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])"
)
_PLATFORM = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_INVALID_URL_CHARS = re.compile(r'[\x00-\x20\x60\x7f-\x9f\\<>"{}|^]|%(?![0-9A-Fa-f]{2})')


def _validate_date(value: str) -> None:
    match = _RFC3339.fullmatch(value) if isinstance(value, str) else None
    if match:
        try:
            if match[1] != "60":
                datetime.fromisoformat(value.upper())
                return
            # A leap second must occur at the end of a UTC month.
            utc = datetime.fromisoformat(value[:17].upper() + "59" + value[19:].upper()).astimezone(timezone.utc)
            if (utc.hour, utc.minute, utc.day) == (23, 59, calendar.monthrange(utc.year, utc.month)[1]):
                return
        except (ValueError, OverflowError):
            pass
    raise ValueError("pub_date must be an RFC 3339 timestamp")


def _validate_url(value: str) -> None:
    try:
        if (
            not isinstance(value, str) or not value.lower().startswith("https://")
            or _INVALID_URL_CHARS.search(value) or any(char.isspace() for char in value) or "#" in value
        ):
            raise ValueError
        parts = urlsplit(value)
        host = parts.hostname
        if not host or "@" in parts.netloc or parts.netloc.endswith(":") or parts.port == 0:
            raise ValueError
        if parts.netloc.startswith("["):
            # urlsplit validates the bracketed IP itself but does not reject junk after the bracket.
            if not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", parts.netloc):
                raise ValueError
        elif not all(_DNS_LABEL.fullmatch(label) for label in host.encode("idna").decode().removesuffix(".").split(".")):
            raise ValueError
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Download URL must be a valid HTTPS URL without userinfo or a fragment") from exc


def _decode_base64(value: str) -> bytes:
    decoded = base64.b64decode(value, validate=True)
    if not decoded or base64.b64encode(decoded).decode("ascii") != value:
        raise ValueError("Expected non-empty standard base64")
    return decoded


def _validate_signature(value: str) -> str:
    try:
        signature = value.strip() if isinstance(value, str) else ""
        # Tauri stores a base64-encoded minisign text block, not a raw Ed25519 signature.
        minisign = _decode_base64(signature).decode("utf-8").replace("\r\n", "\n").removesuffix("\n")
        untrusted, encoded_packet, trusted, encoded_global = minisign.split("\n")
        packet = _decode_base64(encoded_packet)
        if (
            not untrusted.startswith("untrusted comment: ")
            or not trusted.startswith("trusted comment: ")
            or len(packet) != 74
            or packet[:2] not in (b"Ed", b"ED")
            or len(_decode_base64(encoded_global)) != 64
        ):
            raise ValueError
    except ValueError as exc:
        raise ValueError("Signature must be a base64-encoded Tauri minisign .sig") from exc
    return signature


def _platform_entry(platform: str, url: str, signature: str) -> dict[str, str]:
    if not isinstance(platform, str) or not _PLATFORM.fullmatch(platform):
        raise ValueError("Invalid updater platform target")
    _validate_url(url)
    return {"url": url, "signature": _validate_signature(signature)}


def generate_manifest(
    *, version: str, platform: str, url: str, signature: str,
    notes: str | None = None, pub_date: str | None = None, existing: dict | None = None,
) -> dict:
    """Build one release manifest, optionally adding to a manifest of the same version."""
    if not isinstance(version, str) or not _SEMVER.fullmatch(version):
        raise ValueError("Version must be valid SemVer (for example, 0.3.0-alpha.1)")
    entry = _platform_entry(platform, url, signature)
    platforms = {}
    if existing is not None:
        if not isinstance(existing, dict) or existing.get("version") != version:
            raise ValueError("Existing manifest must have the same release version")
        existing_platforms = existing.get("platforms")
        if not isinstance(existing_platforms, dict):
            raise ValueError("Existing manifest must contain a platforms object")
        for target, current in existing_platforms.items():
            if target == platform:
                continue
            if not isinstance(current, dict):
                raise ValueError(f"Invalid entry for existing platform {target}")
            platforms[target] = _platform_entry(target, current.get("url"), current.get("signature"))
        if notes is None:
            notes = existing.get("notes")
        if pub_date is None:
            pub_date = existing.get("pub_date")

    if notes is not None and not isinstance(notes, str):
        raise ValueError("Release notes must be text")
    if pub_date is None:
        pub_date = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    _validate_date(pub_date)
    platforms[platform] = entry
    return {"version": version, "notes": notes or "", "pub_date": pub_date, "platforms": platforms}


def _write_manifest(out: Path, manifest: dict) -> None:
    # Write in the same directory so an in-place merge can replace latest.json atomically.
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=out.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(out)
    finally:
        temp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    notes = parser.add_mutually_exclusive_group()
    notes.add_argument("--notes")
    notes.add_argument("--notes-file", type=Path)
    parser.add_argument("--pub-date")
    parser.add_argument("--platform", required=True)
    parser.add_argument("--url", required=True)
    signature = parser.add_mutually_exclusive_group(required=True)
    signature.add_argument("--sig-file", type=Path)
    signature.add_argument("--signature")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--merge-existing", type=Path)
    args = parser.parse_args(argv)
    try:
        existing = None
        if args.merge_existing is not None:
            existing = json.loads(args.merge_existing.read_text(encoding="utf-8"))
            if not isinstance(existing, dict):
                raise ValueError("Existing manifest must be a JSON object")
        manifest = generate_manifest(
            version=args.version, platform=args.platform, url=args.url,
            signature=args.sig_file.read_text(encoding="utf-8") if args.sig_file else args.signature,
            notes=args.notes_file.read_text(encoding="utf-8") if args.notes_file else args.notes,
            pub_date=args.pub_date, existing=existing,
        )
        _write_manifest(args.out, manifest)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

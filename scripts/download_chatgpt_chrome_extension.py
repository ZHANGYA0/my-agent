"""Download the unmodified Chrome package from Google's public update service.

Does not install, unpack to disk, register, or weaken browser settings. Verify CRX3
developer and pinned Google store signatures before presenting the file to a user.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import struct
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "workspace/downloads"
EXTENSION_ID = "hehggadaopoacecdllhhajmbjkdcmajg"
UPDATE_URL = "https://clients2.google.com/service/update2/crx"
PUBLISHER_KEY_SHA256 = "61f7f2a6bfcf74cd0bc1fe2497cc9b04254c658f79f2145392867ea8366367cf"
MAX_BYTES = 128 * 1024 * 1024


def varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if offset >= len(data):
            raise ValueError("Truncated protobuf varint")
        octet = data[offset]
        offset += 1
        value |= (octet & 127) << shift
        if not octet & 128:
            return value, offset
    raise ValueError("Invalid protobuf varint")


def fields(data: bytes) -> dict[int, list[bytes]]:
    result: dict[int, list[bytes]] = {}
    offset = 0
    while offset < len(data):
        tag, offset = varint(data, offset)
        wire = tag & 7
        if wire == 2:
            length, offset = varint(data, offset)
            if length > len(data) - offset:
                raise ValueError("Truncated protobuf field")
            result.setdefault(tag >> 3, []).append(data[offset : offset + length])
            offset += length
        elif wire == 0:
            _, offset = varint(data, offset)
        elif wire in {1, 5}:
            offset += 8 if wire == 1 else 4
            if offset > len(data):
                raise ValueError("Truncated fixed-width protobuf field")
        else:
            raise ValueError(f"Unsupported protobuf wire format: {wire}")
    return result


def extension_id(raw: bytes) -> str:
    return "".join(chr(ord("a") + int(octet, 16)) for octet in raw.hex())


def inspect_package(data: bytes) -> dict[str, Any]:
    if len(data) < 12 or data[:4] != b"Cr24":
        raise ValueError("Not an original CRX package")
    version, size = struct.unpack_from("<II", data, 4)
    if version != 3 or size > 1024 * 1024 or 12 + size >= len(data):
        raise ValueError("Invalid/unsupported CRX3 header")
    header = fields(data[12 : 12 + size])
    signed_header = header[10000]
    if len(signed_header) != 1:
        raise ValueError("Ambiguous signed header")
    signed_data = signed_header[0]
    declared_id = fields(signed_data)[1]
    if len(declared_id) != 1 or len(declared_id[0]) != 16:
        raise ValueError("Invalid signed extension ID")
    if extension_id(declared_id[0]) != EXTENSION_ID:
        raise ValueError("Wrong extension ID")
    archive = data[12 + size :]
    message = b"CRX3 SignedData\x00" + struct.pack("<I", len(signed_data)) + signed_data + archive
    developer = False
    publisher = False
    verified = 0
    for field_id in (2, 3):
        for proof in header.get(field_id, []):
            parsed = fields(proof)
            public_der, signature = parsed[1][0], parsed[2][0]
            key = serialization.load_der_public_key(public_der)
            if field_id == 2 and isinstance(key, rsa.RSAPublicKey):
                key.verify(signature, message, padding.PKCS1v15(), hashes.SHA256())
            elif field_id == 3 and isinstance(key, ec.EllipticCurvePublicKey):
                key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
            else:
                raise ValueError("CRX signature algorithm/key mismatch")
            digest = hashlib.sha256(public_der).digest()
            developer |= extension_id(digest[:16]) == EXTENSION_ID
            publisher |= digest.hex() == PUBLISHER_KEY_SHA256
            verified += 1
    if not developer or not publisher:
        raise ValueError("Missing verified developer or pinned Google store proof")
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        manifest_info = zipped.getinfo("manifest.json")
        if manifest_info.file_size > 1024 * 1024:
            raise ValueError("Oversized manifest")
        manifest = cast(dict[str, Any], json.loads(zipped.read(manifest_info)))
        package_version = manifest.get("version")
        if not isinstance(package_version, str) or not re.fullmatch(r"[0-9.]+", package_version):
            raise ValueError("Invalid extension version")
        return {
            "extension_id": EXTENSION_ID,
            "package_version": package_version,
            "manifest_name": manifest.get("name"),
            "manifest_version": manifest.get("manifest_version"),
            "minimum_chrome_version": manifest.get("minimum_chrome_version"),
            "archive_file_count": len(zipped.infolist()),
            "verified_signatures": verified,
            "developer_signature_verified": developer,
            "google_store_signature_verified": publisher,
            "bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }


def main() -> None:
    OUTPUT.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    report_path = OUTPUT / f"chatgpt-chrome-download-{timestamp}.json"
    report: dict[str, Any] = {
        "time_utc": datetime.now(UTC).isoformat(),
        "source": "Google public Chrome Web Store update service",
        "requests": [],
        "installed": False,
        "browser_settings_changed": False,
    }
    try:
        target = str(
            httpx.URL(
                UPDATE_URL,
                params={
                    "response": "redirect",
                    "prodversion": "155.0.0.0",
                    "acceptformat": "crx3",
                    "x": f"id={EXTENSION_ID}&uc",
                },
            )
        )
        data = b""
        with httpx.Client(timeout=45, trust_env=False, follow_redirects=False) as client:
            for _ in range(4):
                parsed = urlsplit(target)
                if parsed.scheme != "https" or parsed.hostname not in {
                    "clients2.google.com",
                    "clients2.googleusercontent.com",
                }:
                    raise ValueError("Redirect outside declared official Google distribution hosts")
                with client.stream("GET", target) as response:
                    report["requests"].append(
                        {
                            "url": target,
                            "status": response.status_code,
                            "content_type": response.headers.get("content-type"),
                        }
                    )
                    if response.is_redirect:
                        target = str(response.url.join(response.headers["location"]))
                        continue
                    response.raise_for_status()
                    buffer = bytearray()
                    for chunk in response.iter_bytes():
                        if len(buffer) + len(chunk) > MAX_BYTES:
                            raise ValueError("Official package exceeded diagnostic download bound")
                        buffer.extend(chunk)
                    data = bytes(buffer)
                    break
            else:
                raise ValueError("Too many redirects")
        details = inspect_package(data)
        report.update(details)
        # Negative control: a modified archive must fail signature verification.
        modified = data[:-1] + bytes([data[-1] ^ 1])
        try:
            inspect_package(modified)
        except InvalidSignature:
            report["tampered_package_rejected"] = True
        else:
            raise ValueError("Tamper test unexpectedly passed")
        path = OUTPUT / f"chatgpt-chrome-{details['package_version']}.crx"
        if path.exists():
            if path.read_bytes() != data:
                raise FileExistsError("Existing download differs; not overwritten")
        else:
            with path.open("xb") as output:
                output.write(data)
        report.update({"status": "downloaded_and_signature_checked", "path": str(path)})
    except Exception as error:
        report.update({"status": "failed", "error_type": type(error).__name__, "error": str(error)})
        raise
    finally:
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
        print(json.dumps({"report": str(report_path), **report}, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    main()

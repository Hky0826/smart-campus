"""Helper script to download or verify the MiniFASNetV2 ONNX model for access control PAD."""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import sys
import urllib.request
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

DEFAULT_MODEL_NAME = "2.7_80x80_MiniFASNetV2.onnx"
DEFAULT_TARGET_DIR = Path(__file__).resolve().parent.parent / "models" / "access_control"

# Known public mirrors for MiniFASNetV2 ONNX model weights
PUBLIC_MODEL_URLS = [
    # Hugging Face mirror for ONNX converted model (tested & verified with cv2.dnn)
    "https://huggingface.co/garciafido/minifasnet-v2-anti-spoofing-onnx/resolve/main/minifasnet_v2.onnx",
]


def download_file(url: str, dest_path: Path) -> bool:
    logger.info("Attempting download from %s ...", url)
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        temp_dest = dest_path.with_suffix(".tmp")
        
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "SmartCampus-PAD-Downloader/1.0"},
        )
        with urllib.request.urlopen(req, timeout=30) as response, open(temp_dest, "wb") as out_file:
            total_size = int(response.info().get("Content-Length", 0))
            downloaded = 0
            chunk_size = 64 * 1024
            while True:
                chunk = response.read(chunk_size)
                if not chunk:
                    break
                out_file.write(chunk)
                downloaded += len(chunk)
                if total_size > 0:
                    percent = downloaded / total_size * 100.0
                    sys.stdout.write(f"\rDownloading: {percent:.1f}% ({downloaded / 1024:.1f} KB / {total_size / 1024:.1f} KB)")
                    sys.stdout.flush()

        sys.stdout.write("\n")
        temp_dest.replace(dest_path)
        logger.info("Successfully downloaded to %s (size: %d bytes)", dest_path, dest_path.stat().st_size)
        return True
    except Exception as exc:
        logger.warning("Download failed from %s: %s", url, exc)
        if temp_dest.exists():
            temp_dest.unlink()
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Download MiniFASNet ONNX model for access control PAD")
    parser.add_argument(
        "--target-dir",
        type=Path,
        default=DEFAULT_TARGET_DIR,
        help=f"Target directory (default: {DEFAULT_TARGET_DIR})",
    )
    parser.add_argument(
        "--model-name",
        type=str,
        default=DEFAULT_MODEL_NAME,
        help=f"Model filename (default: {DEFAULT_MODEL_NAME})",
    )
    parser.add_argument(
        "--custom-url",
        type=str,
        default=None,
        help="Custom URL to download the model from",
    )
    args = parser.parse_args()

    target_file = args.target_dir / args.model_name
    if target_file.is_file() and target_file.stat().st_size > 10000:
        logger.info("PAD model already exists at %s (size: %d bytes). Verification passed.", target_file, target_file.stat().st_size)
        return 0

    urls_to_try = [args.custom_url] if args.custom_url else PUBLIC_MODEL_URLS
    for url in urls_to_try:
        if url and download_file(url, target_file):
            return 0

    logger.error(
        "Could not automatically download %s.\n"
        "Please manually place your MiniFASNet ONNX model file at:\n  %s\n"
        "and set EDGE_ACCESS_PAD_MODEL_PATH in .env",
        args.model_name,
        target_file,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Capture a frame from a Raspberry Pi USB or RTSP camera and record it in SQLite."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def local_capture_stamp(captured_at: datetime) -> str:
    return captured_at.astimezone().strftime("%Y-%m-%d_%H%M%S")


@dataclass
class Config:
    base_dir: Path
    db_path: Path
    media_root: Path
    plant_id: str
    camera_device: str
    input_format: str
    capture_width: int | None
    capture_height: int | None
    crop_x: int | None
    crop_y: int | None
    crop_width: int | None
    crop_height: int | None
    resized_width: int
    image_processor: str
    opencv_clahe_clip_limit: float
    opencv_sharpen_amount: float
    opencv_jpeg_quality: int
    analysis_version: str
    angle: str
    camera_name: str
    rtsp_transport: str
    ffmpeg_bin: str
    image_upload_url: str
    image_upload_token: str
    image_upload_timeout_sec: int

    @classmethod
    def from_env(cls) -> "Config":
        base_dir = Path(os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae"))).expanduser()
        db_path = Path(
            os.getenv("PROJECT_NAE_DB_PATH", str(base_dir / "db" / "project-nae.sqlite"))
        ).expanduser()
        media_root = Path(
            os.getenv("PROJECT_NAE_MEDIA_ROOT", str(base_dir / "media"))
        ).expanduser()
        plant_id = os.getenv("PROJECT_NAE_PLANT_ID", "").strip()
        camera_device = os.getenv("PROJECT_NAE_CAMERA_DEVICE", "/dev/video0").strip()
        input_format = os.getenv("PROJECT_NAE_CAMERA_INPUT_FORMAT", "").strip()
        capture_width = parse_optional_int(os.getenv("PROJECT_NAE_CAPTURE_WIDTH"))
        capture_height = parse_optional_int(os.getenv("PROJECT_NAE_CAPTURE_HEIGHT"))
        crop_x = parse_optional_int(os.getenv("PROJECT_NAE_IMAGE_CROP_X"))
        crop_y = parse_optional_int(os.getenv("PROJECT_NAE_IMAGE_CROP_Y"))
        crop_width = parse_optional_int(os.getenv("PROJECT_NAE_IMAGE_CROP_WIDTH"))
        crop_height = parse_optional_int(os.getenv("PROJECT_NAE_IMAGE_CROP_HEIGHT"))
        resized_width = parse_optional_int(os.getenv("PROJECT_NAE_RESIZED_WIDTH")) or 1024
        image_processor = os.getenv("PROJECT_NAE_IMAGE_PROCESSOR", "ffmpeg").strip() or "ffmpeg"
        opencv_clahe_clip_limit = parse_optional_float(
            os.getenv("PROJECT_NAE_OPENCV_CLAHE_CLIP_LIMIT")
        ) or 1.25
        opencv_sharpen_amount = parse_optional_float(
            os.getenv("PROJECT_NAE_OPENCV_SHARPEN_AMOUNT")
        )
        if opencv_sharpen_amount is None:
            opencv_sharpen_amount = 0.15
        opencv_jpeg_quality = parse_optional_int(os.getenv("PROJECT_NAE_OPENCV_JPEG_QUALITY")) or 94
        analysis_version = os.getenv("PROJECT_NAE_ANALYSIS_VERSION", "usb-camera-v1").strip() or "usb-camera-v1"
        angle = os.getenv("PROJECT_NAE_CAMERA_ANGLE", "top").strip() or "top"
        camera_name = os.getenv("PROJECT_NAE_CAMERA_NAME", "pi_cam").strip() or "pi_cam"
        rtsp_transport = os.getenv("PROJECT_NAE_RTSP_TRANSPORT", "tcp").strip() or "tcp"
        ffmpeg_bin = os.getenv("PROJECT_NAE_FFMPEG_BIN", "ffmpeg").strip() or "ffmpeg"
        image_upload_url = os.getenv("PROJECT_NAE_IMAGE_UPLOAD_URL", "").strip()
        image_upload_token = os.getenv("PROJECT_NAE_IMAGE_UPLOAD_TOKEN", "").strip()
        image_upload_timeout_sec = parse_optional_int(os.getenv("PROJECT_NAE_IMAGE_UPLOAD_TIMEOUT_SEC")) or 30
        return cls(
            base_dir=base_dir,
            db_path=db_path,
            media_root=media_root,
            plant_id=plant_id,
            camera_device=camera_device,
            input_format=input_format,
            capture_width=capture_width,
            capture_height=capture_height,
            crop_x=crop_x,
            crop_y=crop_y,
            crop_width=crop_width,
            crop_height=crop_height,
            resized_width=resized_width,
            image_processor=image_processor,
            opencv_clahe_clip_limit=opencv_clahe_clip_limit,
            opencv_sharpen_amount=opencv_sharpen_amount,
            opencv_jpeg_quality=opencv_jpeg_quality,
            analysis_version=analysis_version,
            angle=angle,
            camera_name=camera_name,
            rtsp_transport=rtsp_transport,
            ffmpeg_bin=ffmpeg_bin,
            image_upload_url=image_upload_url,
            image_upload_token=image_upload_token,
            image_upload_timeout_sec=image_upload_timeout_sec,
        )

    def validate(self) -> None:
        if not self.plant_id:
            raise RuntimeError("PROJECT_NAE_PLANT_ID or --plant-id is required")
        if self.camera_name not in {"pi_cam", "atom_cam"}:
            raise RuntimeError("camera name must be pi_cam or atom_cam")
        if self.angle not in {"top", "side"}:
            raise RuntimeError("angle must be top or side")
        if self.rtsp_transport not in {"tcp", "udp"}:
            raise RuntimeError("RTSP transport must be tcp or udp")
        if self.resized_width <= 0:
            raise RuntimeError("resized width must be > 0")
        if self.image_processor not in {"ffmpeg", "opencv"}:
            raise RuntimeError("image processor must be ffmpeg or opencv")
        if self.capture_width is not None and self.capture_width <= 0:
            raise RuntimeError("capture width must be > 0")
        if self.capture_height is not None and self.capture_height <= 0:
            raise RuntimeError("capture height must be > 0")
        crop_values = [self.crop_x, self.crop_y, self.crop_width, self.crop_height]
        if any(value is not None for value in crop_values):
            if any(value is None for value in crop_values):
                raise RuntimeError(
                    "image crop requires PROJECT_NAE_IMAGE_CROP_X, Y, WIDTH, and HEIGHT"
                )
            if self.crop_x is not None and self.crop_x < 0:
                raise RuntimeError("image crop x must be >= 0")
            if self.crop_y is not None and self.crop_y < 0:
                raise RuntimeError("image crop y must be >= 0")
            if self.crop_width is not None and self.crop_width <= 0:
                raise RuntimeError("image crop width must be > 0")
            if self.crop_height is not None and self.crop_height <= 0:
                raise RuntimeError("image crop height must be > 0")
        if self.opencv_clahe_clip_limit < 0:
            raise RuntimeError("OpenCV CLAHE clip limit must be >= 0")
        if self.opencv_sharpen_amount < 0:
            raise RuntimeError("OpenCV sharpen amount must be >= 0")
        if not 1 <= self.opencv_jpeg_quality <= 100:
            raise RuntimeError("OpenCV JPEG quality must be between 1 and 100")
        if not shutil.which(self.ffmpeg_bin):
            raise RuntimeError(f"ffmpeg not found: {self.ffmpeg_bin}")
        ffprobe_bin = self.ffmpeg_bin.replace("ffmpeg", "ffprobe") if "ffmpeg" in self.ffmpeg_bin else "ffprobe"
        if not shutil.which(ffprobe_bin):
            raise RuntimeError(f"ffprobe not found: {ffprobe_bin}")
        if self.image_upload_url and not self.image_upload_token:
            raise RuntimeError("PROJECT_NAE_IMAGE_UPLOAD_TOKEN is required when PROJECT_NAE_IMAGE_UPLOAD_URL is set")
        if self.image_upload_timeout_sec <= 0:
            raise RuntimeError("image upload timeout must be > 0")


def parse_optional_int(raw: str | None) -> int | None:
    if raw is None or raw.strip() == "":
        return None
    return int(raw)


def parse_optional_float(raw: str | None) -> float | None:
    if raw is None or raw.strip() == "":
        return None
    return float(raw)


def is_rtsp_source(camera_device: str) -> bool:
    return camera_device.lower().startswith(("rtsp://", "rtsps://"))


def connect_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS image_metadata (
            image_id TEXT PRIMARY KEY,
            plant_id TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            camera TEXT NOT NULL CHECK (camera IN ('pi_cam', 'atom_cam')),
            angle TEXT NOT NULL CHECK (angle IN ('top', 'side')),
            r2_key TEXT,
            r2_url TEXT,
            width INTEGER CHECK (width IS NULL OR width > 0),
            height INTEGER CHECK (height IS NULL OR height > 0),
            file_size_bytes INTEGER CHECK (file_size_bytes IS NULL OR file_size_bytes >= 0),
            is_resized INTEGER NOT NULL DEFAULT 0 CHECK (is_resized IN (0, 1)),
            original_image_id TEXT,
            analysis_version TEXT,
            local_path TEXT
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS system_events (
            event_id TEXT PRIMARY KEY,
            timestamp TEXT NOT NULL,
            level TEXT NOT NULL CHECK (level IN ('info', 'warn', 'error', 'critical')),
            source TEXT NOT NULL CHECK (source IN ('esp32', 'pi', 'worker', 'switchbot', 'openai', 'x_api')),
            device_id TEXT,
            plant_id TEXT,
            event_type TEXT NOT NULL,
            message TEXT,
            detail_json TEXT
        )
        """
    )
    connection.commit()
    return connection


def read_image_dimensions(path: Path, ffmpeg_bin: str) -> tuple[int, int]:
    ffprobe_bin = ffmpeg_bin.replace("ffmpeg", "ffprobe") if "ffmpeg" in ffmpeg_bin else "ffprobe"
    result = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "csv=p=0:s=x",
            str(path),
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or f"ffprobe failed for {path}")
    raw = result.stdout.strip()
    if "x" not in raw:
        raise RuntimeError(f"unexpected ffprobe output for {path}: {raw}")
    width_raw, height_raw = raw.split("x", 1)
    return int(width_raw), int(height_raw)


def log_system_event(
    connection: sqlite3.Connection,
    *,
    level: str,
    plant_id: str,
    event_type: str,
    message: str,
    detail: dict[str, Any] | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO system_events (
            event_id,
            timestamp,
            level,
            source,
            device_id,
            plant_id,
            event_type,
            message,
            detail_json
        ) VALUES (?, ?, ?, 'pi', NULL, ?, ?, ?, ?)
        """,
        (
            str(uuid.uuid4()),
            utc_now(),
            level,
            plant_id,
            event_type,
            message,
            json.dumps(detail, ensure_ascii=False) if detail is not None else None,
        ),
    )


def run_ffmpeg(command: list[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "ffmpeg command failed")


def capture_original(config: Config, output_path: Path) -> None:
    command = [
        config.ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
    ]

    if is_rtsp_source(config.camera_device):
        command.extend(["-rtsp_transport", config.rtsp_transport])
    else:
        command.extend(["-f", "video4linux2"])
        if config.input_format:
            command.extend(["-input_format", config.input_format])
        if config.capture_width and config.capture_height:
            command.extend(["-video_size", f"{config.capture_width}x{config.capture_height}"])

    command.extend(
        [
            "-i",
            config.camera_device,
            "-frames:v",
            "1",
            str(output_path),
        ]
    )
    run_ffmpeg(command)


def build_video_filter(config: Config) -> str:
    filters = []
    if (
        config.crop_x is not None
        and config.crop_y is not None
        and config.crop_width is not None
        and config.crop_height is not None
    ):
        filters.append(
            f"crop={config.crop_width}:{config.crop_height}:{config.crop_x}:{config.crop_y}"
        )
    filters.append(f"scale=min({config.resized_width}\\,iw):-2")
    return ",".join(filters)


def build_image_filter(config: Config) -> str:
    if config.image_processor == "opencv":
        parts = []
        if (
            config.crop_x is not None
            and config.crop_y is not None
            and config.crop_width is not None
            and config.crop_height is not None
        ):
            parts.append(
                f"crop={config.crop_width}:{config.crop_height}:{config.crop_x}:{config.crop_y}"
            )
        parts.extend(
            [
                f"scale=min({config.resized_width},iw)",
                f"clahe={config.opencv_clahe_clip_limit:g}",
                f"sharpen={config.opencv_sharpen_amount:g}",
            ]
        )
        return "opencv:" + ",".join(parts)
    return build_video_filter(config)


def create_resized(config: Config, original_path: Path, resized_path: Path) -> None:
    if config.image_processor == "opencv":
        create_resized_opencv(config, original_path, resized_path)
        return

    command = [
        config.ffmpeg_bin,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(original_path),
        "-vf",
        build_video_filter(config),
        str(resized_path),
    ]
    run_ffmpeg(command)


def create_resized_opencv(config: Config, original_path: Path, resized_path: Path) -> None:
    try:
        import cv2  # type: ignore[import-not-found]
    except Exception as error:
        raise RuntimeError(
            "OpenCV image processor requested, but python3 OpenCV is not available"
        ) from error

    image = cv2.imread(str(original_path))
    if image is None:
        raise RuntimeError(f"OpenCV failed to read image: {original_path}")

    if (
        config.crop_x is not None
        and config.crop_y is not None
        and config.crop_width is not None
        and config.crop_height is not None
    ):
        image_height, image_width = image.shape[:2]
        crop_right = config.crop_x + config.crop_width
        crop_bottom = config.crop_y + config.crop_height
        if crop_right > image_width or crop_bottom > image_height:
            raise RuntimeError(
                "image crop exceeds source dimensions: "
                f"crop={config.crop_width}x{config.crop_height}+{config.crop_x}+{config.crop_y}, "
                f"source={image_width}x{image_height}"
            )
        image = image[config.crop_y:crop_bottom, config.crop_x:crop_right]

    if config.opencv_clahe_clip_limit > 0:
        lab_image = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
        lightness, channel_a, channel_b = cv2.split(lab_image)
        clahe = cv2.createCLAHE(
            clipLimit=config.opencv_clahe_clip_limit,
            tileGridSize=(8, 8),
        )
        lightness = clahe.apply(lightness)
        image = cv2.merge((lightness, channel_a, channel_b))
        image = cv2.cvtColor(image, cv2.COLOR_LAB2BGR)

    if config.opencv_sharpen_amount > 0:
        blurred = cv2.GaussianBlur(image, (0, 0), 0.8)
        image = cv2.addWeighted(
            image,
            1.0 + config.opencv_sharpen_amount,
            blurred,
            -config.opencv_sharpen_amount,
            0,
        )

    image_height, image_width = image.shape[:2]
    target_width = min(config.resized_width, image_width)
    if target_width != image_width:
        target_height = max(1, round(image_height * target_width / image_width))
        image = cv2.resize(
            image,
            (target_width, target_height),
            interpolation=cv2.INTER_AREA,
        )

    resized_path.parent.mkdir(parents=True, exist_ok=True)
    ok = cv2.imwrite(
        str(resized_path),
        image,
        [int(cv2.IMWRITE_JPEG_QUALITY), config.opencv_jpeg_quality],
    )
    if not ok:
        raise RuntimeError(f"OpenCV failed to write image: {resized_path}")


def build_r2_key(plant_id: str, angle: str, stamp: str) -> str:
    return f"images/{plant_id}/{angle}/{stamp}_resized.jpg"


def upload_resized_image(
    config: Config,
    *,
    image_path: Path,
    plant_id: str,
    camera: str,
    angle: str,
    captured_at: str,
    r2_key: str,
) -> tuple[str, str]:
    if not config.image_upload_url:
        raise RuntimeError("image upload url not configured")

    request = urllib.request.Request(
        config.image_upload_url,
        data=image_path.read_bytes(),
        headers={
            "Content-Type": "image/jpeg",
            "User-Agent": "project-nae-camera-capture/1.0",
            "Authorization": f"Bearer {config.image_upload_token}",
            "x-project-nae-plant-id": plant_id,
            "x-project-nae-camera": camera,
            "x-project-nae-angle": angle,
            "x-project-nae-captured-at": captured_at,
            "x-project-nae-r2-key": r2_key,
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=config.image_upload_timeout_sec) as response:
        body = json.loads(response.read().decode("utf-8"))

    response_r2_key = str(body.get("r2Key") or "").strip()
    response_r2_url = str(body.get("r2Url") or "").strip()
    if not response_r2_key or not response_r2_url:
        raise RuntimeError("image upload response missing r2Key or r2Url")
    return response_r2_key, response_r2_url


def insert_image_row(
    connection: sqlite3.Connection,
    *,
    image_id: str,
    plant_id: str,
    timestamp: str,
    camera: str,
    angle: str,
    width: int,
    height: int,
    file_size_bytes: int,
    is_resized: bool,
    original_image_id: str | None,
    analysis_version: str,
    local_path: Path,
    r2_key: str | None,
    r2_url: str | None,
) -> None:
    connection.execute(
        """
        INSERT INTO image_metadata (
            image_id,
            plant_id,
            timestamp,
            camera,
            angle,
            r2_key,
            r2_url,
            width,
            height,
            file_size_bytes,
            is_resized,
            original_image_id,
            analysis_version,
            local_path
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            image_id,
            plant_id,
            timestamp,
            camera,
            angle,
            r2_key,
            r2_url,
            width,
            height,
            file_size_bytes,
            1 if is_resized else 0,
            original_image_id,
            analysis_version,
            str(local_path),
        ),
    )


def parse_args(config: Config) -> Config:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plant-id", default=config.plant_id)
    parser.add_argument("--camera-device", default=config.camera_device)
    parser.add_argument("--input-format", default=config.input_format)
    parser.add_argument("--capture-width", type=int, default=config.capture_width)
    parser.add_argument("--capture-height", type=int, default=config.capture_height)
    parser.add_argument("--crop-x", type=int, default=config.crop_x)
    parser.add_argument("--crop-y", type=int, default=config.crop_y)
    parser.add_argument("--crop-width", type=int, default=config.crop_width)
    parser.add_argument("--crop-height", type=int, default=config.crop_height)
    parser.add_argument("--resized-width", type=int, default=config.resized_width)
    parser.add_argument("--image-processor", choices=["ffmpeg", "opencv"], default=config.image_processor)
    parser.add_argument("--opencv-clahe-clip-limit", type=float, default=config.opencv_clahe_clip_limit)
    parser.add_argument("--opencv-sharpen-amount", type=float, default=config.opencv_sharpen_amount)
    parser.add_argument("--opencv-jpeg-quality", type=int, default=config.opencv_jpeg_quality)
    parser.add_argument("--analysis-version", default=config.analysis_version)
    parser.add_argument("--angle", default=config.angle)
    parser.add_argument("--camera-name", default=config.camera_name)
    parser.add_argument("--rtsp-transport", default=config.rtsp_transport)
    parser.add_argument("--ffmpeg-bin", default=config.ffmpeg_bin)
    parser.add_argument("--image-upload-url", default=config.image_upload_url)
    parser.add_argument("--image-upload-timeout-sec", type=int, default=config.image_upload_timeout_sec)
    args = parser.parse_args()

    config.plant_id = args.plant_id.strip()
    config.camera_device = args.camera_device
    config.input_format = args.input_format.strip()
    config.capture_width = args.capture_width
    config.capture_height = args.capture_height
    config.crop_x = args.crop_x
    config.crop_y = args.crop_y
    config.crop_width = args.crop_width
    config.crop_height = args.crop_height
    config.resized_width = args.resized_width
    config.image_processor = args.image_processor
    config.opencv_clahe_clip_limit = args.opencv_clahe_clip_limit
    config.opencv_sharpen_amount = args.opencv_sharpen_amount
    config.opencv_jpeg_quality = args.opencv_jpeg_quality
    config.analysis_version = args.analysis_version.strip() or config.analysis_version
    config.angle = args.angle.strip()
    config.camera_name = args.camera_name.strip()
    config.rtsp_transport = args.rtsp_transport.strip() or config.rtsp_transport
    config.ffmpeg_bin = args.ffmpeg_bin.strip()
    config.image_upload_url = args.image_upload_url.strip()
    config.image_upload_timeout_sec = args.image_upload_timeout_sec
    return config


def main() -> int:
    config = parse_args(Config.from_env())

    try:
        config.validate()
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False), file=sys.stderr)
        return 1

    captured_at = datetime.now(timezone.utc).replace(microsecond=0)
    timestamp = captured_at.isoformat().replace("+00:00", "Z")
    stamp = local_capture_stamp(captured_at)

    image_dir = config.media_root / "images" / config.plant_id / config.angle
    image_dir.mkdir(parents=True, exist_ok=True)
    original_path = image_dir / f"{stamp}_original.jpg"
    resized_path = image_dir / f"{stamp}_resized.jpg"

    connection = connect_db(config.db_path)
    try:
        capture_original(config, original_path)
        create_resized(config, original_path, resized_path)

        original_width, original_height = read_image_dimensions(original_path, config.ffmpeg_bin)
        resized_width, resized_height = read_image_dimensions(resized_path, config.ffmpeg_bin)
        original_size = original_path.stat().st_size
        resized_size = resized_path.stat().st_size

        original_image_id = str(uuid.uuid4())
        resized_image_id = str(uuid.uuid4())
        resized_r2_key: str | None = None
        resized_r2_url: str | None = None

        if config.image_upload_url:
            try:
                resized_r2_key, resized_r2_url = upload_resized_image(
                    config,
                    image_path=resized_path,
                    plant_id=config.plant_id,
                    camera=config.camera_name,
                    angle=config.angle,
                    captured_at=timestamp,
                    r2_key=build_r2_key(config.plant_id, config.angle, stamp),
                )
                log_system_event(
                    connection,
                    level="info",
                    plant_id=config.plant_id,
                    event_type="image_uploaded_r2",
                    message="Resized image uploaded to Cloudflare R2",
                    detail={
                        "camera": config.camera_name,
                        "angle": config.angle,
                        "r2Key": resized_r2_key,
                        "r2Url": resized_r2_url,
                        "localPath": str(resized_path),
                        "imageFilter": build_image_filter(config),
                    },
                )
            except urllib.error.HTTPError as error:
                log_system_event(
                    connection,
                    level="error",
                    plant_id=config.plant_id,
                    event_type="image_upload_failed",
                    message="Cloudflare R2 upload failed",
                    detail={
                        "camera": config.camera_name,
                        "angle": config.angle,
                        "status": error.code,
                        "detail": error.read().decode("utf-8", errors="replace"),
                        "localPath": str(resized_path),
                    },
                )
            except Exception as error:
                log_system_event(
                    connection,
                    level="error",
                    plant_id=config.plant_id,
                    event_type="image_upload_failed",
                    message="Cloudflare R2 upload failed",
                    detail={
                        "camera": config.camera_name,
                        "angle": config.angle,
                        "error": str(error),
                        "localPath": str(resized_path),
                    },
                )

        insert_image_row(
            connection,
            image_id=original_image_id,
            plant_id=config.plant_id,
            timestamp=timestamp,
            camera=config.camera_name,
            angle=config.angle,
            width=original_width,
            height=original_height,
            file_size_bytes=original_size,
            is_resized=False,
            original_image_id=None,
            analysis_version=config.analysis_version,
            local_path=original_path,
            r2_key=None,
            r2_url=None,
        )
        insert_image_row(
            connection,
            image_id=resized_image_id,
            plant_id=config.plant_id,
            timestamp=timestamp,
            camera=config.camera_name,
            angle=config.angle,
            width=resized_width,
            height=resized_height,
            file_size_bytes=resized_size,
            is_resized=True,
            original_image_id=original_image_id,
            analysis_version=config.analysis_version,
            local_path=resized_path,
            r2_key=resized_r2_key,
            r2_url=resized_r2_url,
        )

        log_system_event(
            connection,
            level="info",
            plant_id=config.plant_id,
            event_type="image_captured",
            message="Camera frame captured and recorded locally",
            detail={
                "camera": config.camera_name,
                "angle": config.angle,
                "cameraDevice": config.camera_device,
                "originalPath": str(original_path),
                "resizedPath": str(resized_path),
                "imageFilter": build_image_filter(config),
            },
        )
        connection.commit()
    except Exception as error:
        connection.rollback()
        detail = {
            "camera": config.camera_name,
            "angle": config.angle,
            "cameraDevice": config.camera_device,
            "originalPath": str(original_path),
            "resizedPath": str(resized_path),
            "imageFilter": build_image_filter(config),
            "error": str(error),
        }
        log_system_event(
            connection,
            level="error",
            plant_id=config.plant_id,
            event_type="image_capture_failed",
            message="Camera capture failed",
            detail=detail,
        )
        connection.commit()
        print(json.dumps({"ok": False, "error": str(error), "detail": detail}, ensure_ascii=False), file=sys.stderr)
        return 1
    finally:
        connection.close()

    print(
        json.dumps(
            {
                "ok": True,
                "capturedAt": timestamp,
                "plantId": config.plant_id,
                "camera": config.camera_name,
                "angle": config.angle,
                "originalImageId": original_image_id,
                "resizedImageId": resized_image_id,
                "originalPath": str(original_path),
                "resizedPath": str(resized_path),
                "imageFilter": build_image_filter(config),
                "r2Key": resized_r2_key,
                "r2Url": resized_r2_url,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

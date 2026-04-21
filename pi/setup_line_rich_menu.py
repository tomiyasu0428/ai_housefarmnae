#!/usr/bin/env python3
"""Create and set the Project Nae LINE rich menu."""

from __future__ import annotations

import argparse
import json
import os
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


API_BASE = "https://api.line.me/v2/bot"
API_DATA_BASE = "https://api-data.line.me/v2/bot"
MENU_NAME = "Project Nae"
MENU_WIDTH = 2500
MENU_HEIGHT = 843


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def load_config(base_dir: Path) -> dict[str, str]:
    config: dict[str, str] = {}
    for name in ("line-webhook.env", "line-report.env"):
        config.update(load_env_file(base_dir / "config" / name))
    config.update({key: value for key, value in os.environ.items() if key.startswith("PROJECT_NAE_") or key.startswith("LINE_")})
    return config


def require_config(config: dict[str, str], key: str) -> str:
    value = config.get(key, "").strip()
    if not value:
        raise RuntimeError(f"{key} is required")
    return value


def choose_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial Unicode.ttf",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default()


def center_text(draw: ImageDraw.ImageDraw, box: tuple[int, int, int, int], text: str, font: ImageFont.ImageFont, fill: str) -> None:
    bbox = draw.multiline_textbbox((0, 0), text, font=font, spacing=20, align="center")
    text_width = bbox[2] - bbox[0]
    text_height = bbox[3] - bbox[1]
    x = box[0] + ((box[2] - box[0]) - text_width) / 2
    y = box[1] + ((box[3] - box[1]) - text_height) / 2
    draw.multiline_text((x, y), text, font=font, fill=fill, spacing=20, align="center")


def create_menu_image(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (MENU_WIDTH, MENU_HEIGHT), "#f4f6f1")
    draw = ImageDraw.Draw(image)
    title_font = choose_font(86, bold=True)
    label_font = choose_font(132, bold=True)
    sub_font = choose_font(54)

    left = (0, 0, MENU_WIDTH // 2, MENU_HEIGHT)
    right = (MENU_WIDTH // 2, 0, MENU_WIDTH, MENU_HEIGHT)

    draw.rectangle(left, fill="#f4f6f1")
    draw.rectangle(right, fill="#eef5f8")
    draw.rectangle((MENU_WIDTH // 2 - 4, 80, MENU_WIDTH // 2 + 4, MENU_HEIGHT - 80), fill="#d8dfd2")
    draw.rounded_rectangle((110, 95, MENU_WIDTH // 2 - 110, MENU_HEIGHT - 95), radius=46, fill="#ffffff", outline="#d8dfd2", width=6)
    draw.rounded_rectangle((MENU_WIDTH // 2 + 110, 95, MENU_WIDTH - 110, MENU_HEIGHT - 95), radius=46, fill="#ffffff", outline="#cbdde5", width=6)

    draw.text((150, 130), "Project Nae", font=title_font, fill="#17211a")
    draw.text((MENU_WIDTH // 2 + 150, 130), "Project Nae", font=title_font, fill="#17211a")
    center_text(draw, (110, 210, MENU_WIDTH // 2 - 110, MENU_HEIGHT - 145), "VIEW\nPLANTS", label_font, "#2f7d4f")
    center_text(draw, (MENU_WIDTH // 2 + 110, 210, MENU_WIDTH - 110, MENU_HEIGHT - 145), "GET\nPHOTO", label_font, "#246b8f")
    center_text(draw, (110, MENU_HEIGHT - 165, MENU_WIDTH // 2 - 110, MENU_HEIGHT - 100), "Open live viewer", sub_font, "#667064")
    center_text(draw, (MENU_WIDTH // 2 + 110, MENU_HEIGHT - 165, MENU_WIDTH - 110, MENU_HEIGHT - 100), "Capture current image", sub_font, "#667064")
    image.save(path, format="PNG", optimize=True)


def line_request(
    method: str,
    url: str,
    token: str,
    *,
    payload: dict[str, Any] | None = None,
    data: bytes | None = None,
    content_type: str = "application/json",
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}"}
    body: bytes | None = data
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = content_type
    elif data is not None:
        headers["Content-Type"] = content_type

    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, context=ssl.create_default_context(), timeout=30) as response:
            response_body = response.read().decode("utf-8")
            if not response_body:
                return {"ok": True, "status": response.status}
            return json.loads(response_body)
    except urllib.error.HTTPError as error:
        error_body = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"LINE API {method} {url} failed: {error.code} {error_body}") from error


def build_rich_menu_payload(view_url: str) -> dict[str, Any]:
    return {
        "size": {"width": MENU_WIDTH, "height": MENU_HEIGHT},
        "selected": True,
        "name": MENU_NAME,
        "chatBarText": "AI栽培メニュー",
        "areas": [
            {
                "bounds": {"x": 0, "y": 0, "width": MENU_WIDTH // 2, "height": MENU_HEIGHT},
                "action": {"type": "uri", "label": "野菜を見る", "uri": view_url},
            },
            {
                "bounds": {"x": MENU_WIDTH // 2, "y": 0, "width": MENU_WIDTH // 2, "height": MENU_HEIGHT},
                "action": {"type": "message", "label": "画像取得", "text": "画像見せて"},
            },
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-dir", default=os.getenv("PROJECT_NAE_HOME", str(Path.home() / "project-nae")))
    parser.add_argument("--plant-id", default="")
    parser.add_argument("--image-path", default="")
    args = parser.parse_args()

    base_dir = Path(args.base_dir).expanduser()
    config = load_config(base_dir)
    token = require_config(config, "LINE_CHANNEL_ACCESS_TOKEN")
    public_base_url = require_config(config, "PROJECT_NAE_PUBLIC_BASE_URL").rstrip("/")
    view_token = require_config(config, "PROJECT_NAE_VIEW_TOKEN")
    plant_id = args.plant_id.strip() or config.get("PROJECT_NAE_PLANT_ID", "basil-001").strip() or "basil-001"
    view_url = f"{public_base_url}/view?{urllib.parse.urlencode({'token': view_token, 'plantId': plant_id})}"

    image_path = Path(args.image_path).expanduser() if args.image_path else base_dir / "assets" / "line-rich-menu-project-nae.png"
    create_menu_image(image_path)
    payload = build_rich_menu_payload(view_url)
    line_request("POST", f"{API_BASE}/richmenu/validate", token, payload=payload)
    created = line_request("POST", f"{API_BASE}/richmenu", token, payload=payload)
    rich_menu_id = str(created.get("richMenuId") or "")
    if not rich_menu_id:
        raise RuntimeError(f"LINE API did not return richMenuId: {created}")

    line_request(
        "POST",
        f"{API_DATA_BASE}/richmenu/{rich_menu_id}/content",
        token,
        data=image_path.read_bytes(),
        content_type="image/png",
    )
    line_request("POST", f"{API_BASE}/user/all/richmenu/{rich_menu_id}", token)

    print(json.dumps({"ok": True, "richMenuId": rich_menu_id, "imagePath": str(image_path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

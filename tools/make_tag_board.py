"""make_tag_board — 정합 앵커 AprilTag 보드 생성 (마스터 §3).

규약: tag36h11, 태그 4개(ID 0–3), 각 변 60mm, A3(420×297mm) 가로 배치.
보드 좌표계(Task Frame T): 원점 = ID 0 태그 중심, 보드 평면 = XY,
X = 우측(ID1 방향), Y = 상단(ID2 방향).

산출물 (기본 assets/tag_board/):
    tag_board_a3.png     — 300dpi 인쇄용 (실측 60mm 검증 눈금 포함)
    tag_board_a3.svg     — 벡터 (마커는 PNG data URI 임베드)
    tag_board_layout.json— 태그 중심 좌표 (ENV-B 의 T_S_tag 배치와 공유)

실행: python3 -m tools.make_tag_board [--out assets/tag_board]
"""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

import numpy as np

# 보드 기하 (m) — layout json 과 PNG/SVG 의 단일 원본
TAG_SIZE_M = 0.060
BOARD_W_M, BOARD_H_M = 0.420, 0.297          # A3 가로
# ID0 중심 = 원점. ID1=+X, ID2=+Y, ID3=대각
TAG_CENTERS_M = {
    0: (0.0, 0.0),
    1: (0.300, 0.0),
    2: (0.0, 0.177),
    3: (0.300, 0.177),
}
# 보드 좌하단 기준 ID0 중심 위치 (보드 안에서의 오프셋)
ORIGIN_OFFSET_M = (0.060, 0.060)


def make_layout() -> dict:
    return {
        "family": "tag36h11",
        "tag_size_m": TAG_SIZE_M,
        "board_size_m": [BOARD_W_M, BOARD_H_M],
        "frame": "T: origin=tag0 center, XY=board plane, "
                 "X→tag1, Y→tag2 (마스터 §3)",
        "tags": {str(i): {"center_xy_m": list(c)}
                 for i, c in TAG_CENTERS_M.items()},
        "origin_offset_in_board_m": list(ORIGIN_OFFSET_M),
    }


def _marker_image(tag_id: int, px: int) -> np.ndarray:
    import cv2
    d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_APRILTAG_36h11)
    return cv2.aruco.generateImageMarker(d, tag_id, px)


def render_png(dpi: int = 300) -> np.ndarray:
    """A3 보드 렌더 (흰 배경 + 4태그 + 라벨/눈금). 반환: (H,W) uint8."""
    import cv2
    mm2px = dpi / 25.4
    W = int(round(BOARD_W_M * 1000 * mm2px))
    H = int(round(BOARD_H_M * 1000 * mm2px))
    tag_px = int(round(TAG_SIZE_M * 1000 * mm2px))
    board = np.full((H, W), 255, dtype=np.uint8)

    for tag_id, (cx, cy) in TAG_CENTERS_M.items():
        # 보드 픽셀 좌표 (y 축 뒤집기: 이미지 상단 = +Y 최대)
        bx_m = ORIGIN_OFFSET_M[0] + cx
        by_m = ORIGIN_OFFSET_M[1] + cy
        px0 = int(round((bx_m - TAG_SIZE_M / 2) * 1000 * mm2px))
        py0 = int(round((BOARD_H_M - by_m - TAG_SIZE_M / 2) * 1000 * mm2px))
        board[py0:py0 + tag_px, px0:px0 + tag_px] = \
            cv2.resize(_marker_image(tag_id, tag_px), (tag_px, tag_px),
                       interpolation=cv2.INTER_NEAREST)
        cv2.putText(board, "ID %d" % tag_id,
                    (px0, py0 + tag_px + int(8 * mm2px)),
                    cv2.FONT_HERSHEY_SIMPLEX, mm2px * 0.12, 0,
                    max(1, int(mm2px * 0.5)))

    # 인쇄 스케일 검증 눈금 (100mm) + 안내
    y = H - int(12 * mm2px)
    x0 = int(10 * mm2px)
    cv2.line(board, (x0, y), (x0 + int(100 * mm2px), y), 0,
             max(1, int(mm2px * 0.5)))
    cv2.putText(board, "100mm scale check | tag36h11 60mm | origin=ID0 "
                "X->ID1 Y->ID2 | print at 100%",
                (x0, y - int(3 * mm2px)),
                cv2.FONT_HERSHEY_SIMPLEX, mm2px * 0.1, 0,
                max(1, int(mm2px * 0.4)))
    return board


def render_svg() -> str:
    """마커 PNG 를 data URI 로 임베드한 A3 SVG (mm 단위)."""
    import cv2
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'width="%gmm" height="%gmm" viewBox="0 0 %g %g">'
        % (BOARD_W_M * 1000, BOARD_H_M * 1000,
           BOARD_W_M * 1000, BOARD_H_M * 1000),
        '<rect width="100%" height="100%" fill="white"/>',
    ]
    for tag_id, (cx, cy) in TAG_CENTERS_M.items():
        img = _marker_image(tag_id, 600)
        ok, buf = cv2.imencode(".png", img)
        assert ok
        uri = "data:image/png;base64," + base64.b64encode(buf).decode()
        x_mm = (ORIGIN_OFFSET_M[0] + cx - TAG_SIZE_M / 2) * 1000
        y_mm = (BOARD_H_M - (ORIGIN_OFFSET_M[1] + cy) - TAG_SIZE_M / 2) * 1000
        parts.append(
            '<image x="%g" y="%g" width="%g" height="%g" href="%s" '
            'image-rendering="pixelated"/>'
            % (x_mm, y_mm, TAG_SIZE_M * 1000, TAG_SIZE_M * 1000, uri))
        parts.append('<text x="%g" y="%g" font-size="6">ID %d</text>'
                     % (x_mm, y_mm + TAG_SIZE_M * 1000 + 8, tag_id))
    parts.append('<text x="10" y="%g" font-size="5">tag36h11 60mm | '
                 'origin=ID0, X→ID1, Y→ID2 | print at 100%% scale</text>'
                 % (BOARD_H_M * 1000 - 6))
    parts.append("</svg>")
    return "\n".join(parts)


def main() -> None:
    import cv2
    ap = argparse.ArgumentParser(description="AprilTag 보드 생성 (마스터 §3)")
    ap.add_argument("--out", default="assets/tag_board")
    ap.add_argument("--dpi", type=int, default=300)
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "tag_board_layout.json").write_text(
        json.dumps(make_layout(), indent=2, ensure_ascii=False),
        encoding="utf-8")
    cv2.imwrite(str(out / "tag_board_a3.png"), render_png(args.dpi))
    (out / "tag_board_a3.svg").write_text(render_svg(), encoding="utf-8")
    print("generated: %s/{tag_board_a3.png, tag_board_a3.svg, "
          "tag_board_layout.json}" % out)
    print("인쇄: A3, 배율 100%% (눈금 100mm 실측 확인) → 작업대 고정 (P6)")


if __name__ == "__main__":
    main()

"""Maa 截图、识别和界面操作的共用适配。"""

from __future__ import annotations

import re
from typing import Any

from maa.context import Context
from maa.define import OCRResult

from . import facade_attr, get_u650_logger

logger = get_u650_logger()


SHOP_PRICE_GLITCH_MAP: dict[tuple[str, int], dict[int, int]] = {
    ("melody", 5): {9072: 72, 9045: 45},
    ("melody", 15): {400320: 320, 400200: 200},
    ("potential_drink", 1): {200160: 160, 200100: 100},
}


def _capture(context: Context):
    return context.tasker.controller.post_screencap().wait().get()


def _click_box_center(context: Context, box: list[int] | tuple[int, int, int, int]) -> None:
    x, y, w, h = int(box[0]), int(box[1]), int(box[2]), int(box[3])
    context.tasker.controller.post_click(x + w // 2, y + h // 2).wait()


def _ocr_region(
    context: Context,
    image,
    roi: list[int],
    expected: list[str] | None = None,
    threshold: float = 0.55,
    only_rec: bool = False,
) -> list[OCRResult]:
    param: dict[str, Any] = {
        "roi": roi,
        "threshold": threshold,
        "only_rec": only_rec,
    }
    if expected:
        param["expected"] = expected
    detail = context.run_recognition(
        "NoteOCR_Text",
        image,
        {"NoteOCR_Text": {"recognition": {"type": "OCR", "param": param}}},
    )
    if not (detail and detail.hit):
        return []
    return [r for r in detail.filtered_results if isinstance(r, OCRResult)]


def _read_wallet_coins(context: Context, image) -> int:
    """读取当前辉光币：先尝试事件钱包图标定位(防展开音符栏偏移)，再回退固定右上角 ROI."""
    try:
        wallet_icon = context.run_recognition("星塔_神经网络_定位事件钱包", image)
        if wallet_icon and wallet_icon.hit and wallet_icon.best_result:
            node_data = context.get_node_data("星塔_神经网络_定位事件钱包") or {}
            dx, dy, w, h = node_data.get("attach", {}).get("amount_roi_offset", [26, -2, 65, 25])
            bx, by, _, _ = wallet_icon.best_result.box
            ocr_hits = _ocr_region(
                context,
                image,
                roi=[max(0, int(bx + dx)), max(0, int(by + dy)), int(w), int(h)],
                expected=[r"\d+"],
                threshold=0.5,
                only_rec=True,
            )
            for hit in ocr_hits:
                digits = re.sub(r"\D", "", hit.text.replace("o", "0").replace("O", "0"))
                if digits:
                    return int(digits)
    except Exception:
        pass

    detail = context.run_recognition("星塔_通用_识别当前金币_agent", image)
    if detail and detail.hit and isinstance(detail.best_result, OCRResult):
        digits = re.sub(r"\D", "", detail.best_result.text)
        if digits:
            return int(digits)
    return -1


def _sanitize_shop_item_price(item) -> None:
    """修正商店价格 OCR 把划线原价与折后价粘连的问题（如 9072->72, 9045->45, 400320->320）."""
    cat = "melody" if "melody" in (item.internal_name or "") else item.internal_name
    table = SHOP_PRICE_GLITCH_MAP.get((cat, int(item.quantity or 0)))
    if table and item.price in table:
        fixed = table[item.price]
        logger.info(
            f"[通用650] 修正商店价格OCR粘连: 格子{item.grid_num} {item.display_name}×{item.quantity} ({item.price} -> {fixed})"
        )
        item.price = fixed


def capture(context: Context):
    return facade_attr("_capture", _capture)(context)


def click_box_center(context: Context, box: list[int] | tuple[int, int, int, int]) -> None:
    facade_attr("_click_box_center", _click_box_center)(context, box)


def read_wallet_coins(context: Context, image) -> int:
    return facade_attr("_read_wallet_coins", _read_wallet_coins)(context, image)

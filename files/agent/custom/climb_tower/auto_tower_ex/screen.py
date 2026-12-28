"""Maa 截图、识别和界面操作的共用适配。"""

from __future__ import annotations

import re
from typing import Any

from maa.context import Context
from maa.define import OCRResult

from . import facade_attr, get_u650_logger

logger = get_u650_logger()


SHOP_PRICE_GLITCH_MAP: dict[tuple[str, int], dict[int, int]] = {
    ("melody", 5): {9072: 72, 9045: 45, 972: 72, 945: 45},
    ("melody", 15): {400320: 320, 400200: 200, 40320: 320, 40200: 200, 4320: 320, 4200: 200},
    ("potential_drink", 1): {200160: 160, 200100: 100, 20160: 160, 20100: 100, 2160: 160, 2100: 100},
}

SHOP_VALID_PRICES: dict[tuple[str, int], tuple[int, ...]] = {
    ("melody", 5): (45, 72, 90),
    ("melody", 15): (200, 320, 400),
    ("potential_drink", 1): (100, 160, 200),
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
    """修正商店价格 OCR 把划线原价/金币图标与实付价粘连或丢零的问题（如 9072->72, 945->45, 400320->320）."""
    cat = "melody" if "melody" in (item.internal_name or "") else item.internal_name
    key = (cat, int(item.quantity or 0))
    raw_price = int(getattr(item, "price", 0) or 0)
    if raw_price <= 0:
        return
    valid_prices = SHOP_VALID_PRICES.get(key)
    if valid_prices and raw_price in valid_prices:
        return

    fixed: int | None = None
    table = SHOP_PRICE_GLITCH_MAP.get(key)
    if table and raw_price in table:
        fixed = table[raw_price]
    elif valid_prices and raw_price > max(valid_prices):
        raw_str = str(raw_price)
        matches = [
            vp
            for vp in valid_prices
            if raw_str.endswith(str(vp)) and len(raw_str) <= len(str(vp)) + 4
        ]
        if len(matches) == 1:
            fixed = matches[0]

    if fixed is not None and fixed != raw_price:
        logger.info(
            f"[通用650] 修正商店价格OCR粘连: 格子{item.grid_num} {item.display_name}×{item.quantity} ({raw_price} -> {fixed})"
        )
        item.price = fixed


def _extract_ocr_box_metrics(box) -> tuple[int, int, int, int]:
    """安全提取 MaaFw Rect/sequence 的 (x, y, w, h)，绝不调用 len(box)."""
    try:
        return int(box[0]), int(box[1]), int(box[2]), int(box[3])
    except (TypeError, IndexError, KeyError, ValueError):
        return 0, 0, 0, 0


def _parse_refresh_cost_ocr(ocr_results, *, min_paid_cost: int = 10) -> int:
    """从刷新花费 OCR 结果中过滤左侧金币图标误识（如 14x12 的 '4'），提取真实刷新费用."""
    if not ocr_results:
        return -1
    parsed: list[tuple[int, float, int, int]] = []
    for r in ocr_results:
        raw_txt = str(getattr(r, "text", "") or "").strip()
        digits = re.sub(r"\D", "", raw_txt)
        if not digits:
            continue
        val = int(digits)
        score = float(getattr(r, "score", 0.0) or 0.0)
        bx, _by, bw, bh = _extract_ocr_box_metrics(getattr(r, "box", None))
        parsed.append((val, score, bx + bw, bw * bh))
    if not parsed:
        return -1

    # 真实刷新费用恒 >= 10（潜能刷新 40 币、商店刷新 100 币）；左侧金币图标在亮背景上偶发被识别为单个数字（如 '4'）
    paid = [row for row in parsed if row[0] >= min_paid_cost]
    if paid:
        best = max(paid, key=lambda row: (row[1] >= 0.85, row[2], row[3], row[1]))
        return best[0]

    if any(row[0] == 0 for row in parsed):
        return 0
    return -1


def _parse_enhancement_cost_ocr(ocr_results) -> int:
    """从商店强化费用 OCR 结果中过滤背景单数字杂讯（如 '2'/'1'/'5'），提取真实强化阶梯费用."""
    if not ocr_results:
        return -1
    parsed: list[tuple[int, float, int, int]] = []
    for r in ocr_results:
        raw_txt = str(getattr(r, "text", "") or "").strip()
        if any(kw in raw_txt for kw in ("免费", "免費", "Free", "free", "無料")):
            val = 0
        else:
            digits = re.sub(r"\D", "", raw_txt)
            if not digits:
                continue
            val = int(digits)
        score = float(getattr(r, "score", 0.0) or 0.0)
        _bx, _by, bw, bh = _extract_ocr_box_metrics(getattr(r, "box", None))
        parsed.append((val, score, bw, bh))
    if not parsed:
        return -1

    # 强化费用为离散阶梯：免费=0，付费>=30且为10的倍数（难度8标准阶梯为 60/120/180/260/340...）
    paid_valid = [row for row in parsed if 30 <= row[0] <= 2000 and row[0] % 10 == 0]
    if paid_valid:
        best = max(
            paid_valid,
            key=lambda row: (
                row[0] >= 60 and row[0] % 20 == 0,
                row[2] >= 60,
                row[1],
                row[2] * row[3],
            ),
        )
        return best[0]

    free_wide = [row for row in parsed if row[0] == 0 and (row[2] == 0 or row[2] >= 35)]
    if free_wide:
        return 0
    if any(row[0] == 0 for row in parsed):
        return 0
    return -1


def _parse_refresh_remaining_ocr(
    ocr_results,
    *,
    max_remaining: int = 2,
    min_score: float = 0.6,
    return_box_width: bool = False,
) -> int | tuple[int, int]:
    """从商店可刷新次数 OCR 结果中过滤越界值（如 '3'）、低置信回退和微小背景噪点（如 14x13）."""
    if not ocr_results:
        return (0, 0) if return_box_width else 0
    valid_pos: list[tuple[int, float, int, int]] = []
    for r in ocr_results:
        raw_txt = str(getattr(r, "text", "") or "").strip()
        digits = re.sub(r"\D", "", raw_txt)
        if not digits:
            continue
        val = int(digits)
        if not (1 <= val <= max_remaining):
            continue
        score = float(getattr(r, "score", 0.0) or 0.0)
        if score < min_score:
            continue
        _bx, _by, bw, bh = _extract_ocr_box_metrics(getattr(r, "box", None))
        if bw > 0 and bh > 0 and bw < 25 and bh < 16:
            continue
        valid_pos.append((val, score, bw, bh))
    if valid_pos:
        best = max(valid_pos, key=lambda row: (row[2] >= 40, row[1], row[2] * row[3]))
        return (best[0], best[2]) if return_box_width else best[0]
    return (0, 0) if return_box_width else 0


def capture(context: Context):
    return facade_attr("_capture", _capture)(context)


def click_box_center(context: Context, box: list[int] | tuple[int, int, int, int]) -> None:
    facade_attr("_click_box_center", _click_box_center)(context, box)


def read_wallet_coins(context: Context, image) -> int:
    return facade_attr("_read_wallet_coins", _read_wallet_coins)(context, image)

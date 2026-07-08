import argparse
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


@dataclass
class Box:
    x: int
    y: int
    w: int
    h: int

    @property
    def area(self) -> int:
        return self.w * self.h

    @property
    def center(self) -> tuple[int, int]:
        return self.x + self.w // 2, self.y + self.h // 2

    def inset(self, ratio: float) -> "Box":
        dx = int(self.w * ratio)
        dy = int(self.h * ratio)
        return Box(self.x + dx, self.y + dy, max(1, self.w - 2 * dx), max(1, self.h - 2 * dy))


def run_adb(args: argparse.Namespace, *cmd: str) -> bytes:
    adb_cmd = [args.adb]
    if args.device:
        adb_cmd += ["-s", args.device]
    adb_cmd += list(cmd)
    return subprocess.check_output(adb_cmd, stderr=subprocess.STDOUT)


def default_adb_path() -> str:
    env_adb = os.environ.get("ADB")
    if env_adb:
        return env_adb

    found = shutil.which("adb")
    if found:
        return found

    common_windows_path = Path(r"C:\platform-tools\adb.exe")
    if common_windows_path.exists():
        return str(common_windows_path)

    return "adb"


def capture_screen(args: argparse.Namespace) -> np.ndarray:
    if args.image:
        image = cv2.imread(args.image, cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError(f"Could not read image: {args.image}")
        return image

    raw = run_adb(args, "exec-out", "screencap", "-p")
    image = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("ADB screenshot decode failed")
    return image


def tap(args: argparse.Namespace, x: int, y: int) -> None:
    run_adb(args, "shell", "input", "tap", str(int(x)), str(int(y)))


def drag(args: argparse.Namespace, x1: int, y1: int, x2: int, y2: int, duration_ms: int) -> None:
    run_adb(
        args,
        "shell",
        "input",
        "swipe",
        str(int(x1)),
        str(int(y1)),
        str(int(x2)),
        str(int(y2)),
        str(int(duration_ms)),
    )


def connected_components(mask: np.ndarray) -> list[Box]:
    count, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), 8)
    boxes: list[Box] = []
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        if area > 0:
            boxes.append(Box(int(x), int(y), int(w), int(h)))
    return boxes


def color_distance_lab(a_bgr: np.ndarray, b_bgr: np.ndarray) -> np.ndarray:
    a_lab = cv2.cvtColor(a_bgr.reshape(1, 1, 3).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.int32)[0, 0]
    b_lab = cv2.cvtColor(b_bgr.astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.int32)
    diff = b_lab - a_lab
    return np.sum(diff * diff, axis=2)


def find_swatch_boxes(image: np.ndarray) -> tuple[Box, Box]:
    h, w = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    # The two color swatches sit above the spectrum. Use non-white pixels instead of saturation
    # because the answer can be very dark and still be the target color.
    upper = np.zeros((h, w), dtype=np.uint8)
    upper[int(h * 0.34) : int(h * 0.62), int(w * 0.15) : int(w * 0.85)] = 1
    colored_blocks = ((gray < 245) & (upper == 1)).astype(np.uint8)
    colored_blocks = cv2.morphologyEx(colored_blocks, cv2.MORPH_OPEN, np.ones((7, 7), np.uint8))
    colored_blocks = cv2.morphologyEx(colored_blocks, cv2.MORPH_CLOSE, np.ones((17, 17), np.uint8))

    candidates = []
    for box in connected_components(colored_blocks):
        ratio = box.w / max(1, box.h)
        if box.area > h * w * 0.006 and 0.65 <= ratio <= 1.45:
            candidates.append(box)

    if len(candidates) < 2:
        raise RuntimeError("Could not find the answer/select color swatches")

    candidates.sort(key=lambda b: (b.y, b.x))
    pair = sorted(candidates[:2], key=lambda b: b.x)
    return pair[0], pair[1]


def find_answer_box(image: np.ndarray) -> Box:
    return find_swatch_boxes(image)[0]


def find_select_box(image: np.ndarray) -> Box:
    return find_swatch_boxes(image)[1]


def find_spectrum_box(image: np.ndarray) -> Box:
    h, w = image.shape[:2]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    lower = np.zeros((h, w), dtype=np.uint8)
    lower[int(h * 0.52) : int(h * 0.95), int(w * 0.03) : int(w * 0.97)] = 1
    not_card = (gray < 245).astype(np.uint8)
    chroma_or_dark = (((hsv[:, :, 1] > 35) | (hsv[:, :, 2] < 90)) & (lower == 1) & (not_card == 1)).astype(np.uint8)
    chroma_or_dark = cv2.morphologyEx(chroma_or_dark, cv2.MORPH_CLOSE, np.ones((21, 21), np.uint8))

    candidates = []
    for box in connected_components(chroma_or_dark):
        ratio = box.w / max(1, box.h)
        if box.area > h * w * 0.05 and ratio > 1.2:
            candidates.append(box)

    if not candidates:
        raise RuntimeError("Could not find the color spectrum")

    return max(candidates, key=lambda b: b.area)


def median_color(image: np.ndarray, box: Box) -> np.ndarray:
    inner = box.inset(0.25)
    patch = image[inner.y : inner.y + inner.h, inner.x : inner.x + inner.w]
    return np.median(patch.reshape(-1, 3), axis=0).astype(np.uint8)


def lab_score(a_bgr: np.ndarray, b_bgr: np.ndarray) -> int:
    a_lab = cv2.cvtColor(a_bgr.reshape(1, 1, 3).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.int32)[0, 0]
    b_lab = cv2.cvtColor(b_bgr.reshape(1, 1, 3).astype(np.uint8), cv2.COLOR_BGR2LAB).astype(np.int32)[0, 0]
    diff = a_lab - b_lab
    return int(np.sum(diff * diff))


def hls_color(bgr: np.ndarray) -> tuple[float, float, float]:
    hls = cv2.cvtColor(bgr.reshape(1, 1, 3).astype(np.uint8), cv2.COLOR_BGR2HLS)[0, 0]
    return float(hls[0]), float(hls[1]), float(hls[2])


def circular_hue_delta(target_h: float, current_h: float) -> float:
    return ((target_h - current_h + 90.0) % 180.0) - 90.0


def circular_hue_diff(a: np.ndarray, b: float) -> np.ndarray:
    return np.abs(((a.astype(np.float32) - float(b) + 90.0) % 180.0) - 90.0)


def estimate_hue_degrees_per_pixel(image: np.ndarray, spectrum: Box, marker: tuple[int, int]) -> float:
    sx = spectrum.x
    sy = spectrum.y
    patch = image[sy : sy + spectrum.h, sx : sx + spectrum.w]
    hls = cv2.cvtColor(patch, cv2.COLOR_BGR2HLS)
    local_marker_x = marker[0] - sx
    local_marker_y = marker[1] - sy

    best_slope = 0.0
    best_span = 0.0
    for y in range(max(0, local_marker_y - 120), min(spectrum.h, local_marker_y + 121), 12):
        row = hls[y, :, :]
        valid = (row[:, 1] > 20) & (row[:, 1] < 235) & (row[:, 2] > 35)
        valid[max(0, local_marker_x - 45) : min(spectrum.w, local_marker_x + 46)] = False
        xs = np.flatnonzero(valid)
        if xs.size < 80:
            continue

        hue_rad = row[xs, 0].astype(np.float32) * np.pi / 90.0
        unwrapped = np.unwrap(hue_rad) * 90.0 / np.pi
        slope, _ = np.polyfit(xs.astype(np.float32), unwrapped, 1)
        span = float(np.max(unwrapped) - np.min(unwrapped))
        if abs(slope) > abs(best_slope) and span > best_span * 0.7:
            best_slope = float(slope)
            best_span = span

    if abs(best_slope) < 0.02:
        # Most observed maps cover roughly one hue cycle across the visible spectrum.
        return 180.0 / max(1, spectrum.w)
    return best_slope


def estimate_lightness_per_pixel(image: np.ndarray, spectrum: Box, marker: tuple[int, int]) -> float:
    sx = spectrum.x
    sy = spectrum.y
    patch = image[sy : sy + spectrum.h, sx : sx + spectrum.w]
    hls = cv2.cvtColor(patch, cv2.COLOR_BGR2HLS)
    local_marker_x = marker[0] - sx
    local_marker_y = marker[1] - sy

    best_slope = 0.0
    for x in range(max(0, local_marker_x - 140), min(spectrum.w, local_marker_x + 141), 14):
        col = hls[:, x, :]
        valid = (col[:, 1] > 10) & (col[:, 1] < 245)
        valid[max(0, local_marker_y - 60) : min(spectrum.h, local_marker_y + 61)] = False
        ys = np.flatnonzero(valid)
        if ys.size < 80:
            continue

        lightness = col[ys, 1].astype(np.float32)
        slope, _ = np.polyfit(ys.astype(np.float32), lightness, 1)
        if abs(slope) > abs(best_slope):
            best_slope = float(slope)

    if abs(best_slope) < 0.02:
        return 255.0 / max(1, spectrum.h)
    return best_slope


def target_x_from_hue(image: np.ndarray, spectrum: Box, target_h: float) -> int:
    patch = image[spectrum.y : spectrum.y + spectrum.h, spectrum.x : spectrum.x + spectrum.w]
    hls = cv2.cvtColor(patch, cv2.COLOR_BGR2HLS)
    row_scores = []

    for y in range(int(spectrum.h * 0.15), int(spectrum.h * 0.85), 10):
        row = hls[y, :, :]
        valid = (row[:, 1] > 25) & (row[:, 1] < 230) & (row[:, 2] > 35)
        if np.count_nonzero(valid) < spectrum.w * 0.35:
            continue

        diff = circular_hue_diff(row[:, 0], target_h)
        diff[~valid] = 999.0
        x = int(np.argmin(diff))
        score = float(diff[x])
        if score < 25:
            row_scores.append((score, x))

    if row_scores:
        row_scores.sort(key=lambda item: item[0])
        best = row_scores[: max(1, min(9, len(row_scores)))]
        return spectrum.x + int(round(float(np.median([x for _, x in best]))))

    return spectrum.x + int(round((target_h / 179.0) * (spectrum.w - 1)))


def target_y_from_lightness(image: np.ndarray, spectrum: Box, target_l: float, target_x: int) -> int:
    patch = image[spectrum.y : spectrum.y + spectrum.h, spectrum.x : spectrum.x + spectrum.w]
    hls = cv2.cvtColor(patch, cv2.COLOR_BGR2HLS)
    local_x = max(0, min(spectrum.w - 1, target_x - spectrum.x))
    cols = []

    for x in range(max(0, local_x - 80), min(spectrum.w, local_x + 81), 8):
        col = hls[:, x, :]
        valid = (col[:, 1] > 4) & (col[:, 1] < 252)
        ys = np.flatnonzero(valid)
        if ys.size < spectrum.h * 0.45:
            continue

        lightness = col[ys, 1].astype(np.float32)
        slope, intercept = np.polyfit(ys.astype(np.float32), lightness, 1)
        if abs(slope) < 0.02:
            continue
        y = (float(target_l) - float(intercept)) / float(slope)
        if -spectrum.h * 0.4 <= y <= spectrum.h * 1.4:
            cols.append(float(y))

    if cols:
        return spectrum.y + int(round(float(np.median(cols))))

    # Observed map: top is dark, bottom is light/white.
    return spectrum.y + int(round((target_l / 255.0) * (spectrum.h - 1)))


def target_point_from_color(image: np.ndarray, spectrum: Box, target_bgr: np.ndarray, margin: int) -> tuple[int, int]:
    target_h, target_l, target_s = hls_color(target_bgr)
    if target_s < 18:
        x = spectrum.center[0]
    else:
        x = target_x_from_hue(image, spectrum, target_h)
    y = target_y_from_lightness(image, spectrum, target_l, x)
    return clamp_point(x, y, spectrum, margin)


def best_spectrum_point(image: np.ndarray, spectrum: Box, target_bgr: np.ndarray) -> tuple[int, int, int]:
    inner = spectrum.inset(0.015)
    patch = image[inner.y : inner.y + inner.h, inner.x : inner.x + inner.w]

    # Ignore the white selector outline and text-like artifacts if they overlap the spectrum.
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    valid = ~((hsv[:, :, 1] < 35) & (hsv[:, :, 2] > 180))
    distances = color_distance_lab(target_bgr, patch)
    distances[~valid] = np.iinfo(np.int32).max

    yy, xx = np.unravel_index(int(np.argmin(distances)), distances.shape)
    return inner.x + int(xx), inner.y + int(yy), int(distances[yy, xx])


def best_spectrum_point_for_drag(
    image: np.ndarray,
    spectrum: Box,
    target_bgr: np.ndarray,
    marker: tuple[int, int],
) -> tuple[int, int, int]:
    inner = spectrum.inset(0.01)
    patch = image[inner.y : inner.y + inner.h, inner.x : inner.x + inner.w]
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)

    valid = ~((hsv[:, :, 1] < 35) & (hsv[:, :, 2] > 180))

    # Remove the white pin outline and the colored fill inside the pin from the searchable map.
    local_marker_x = marker[0] - inner.x
    local_marker_y = marker[1] - inner.y
    yy, xx = np.ogrid[: inner.h, : inner.w]
    marker_radius = max(28, min(image.shape[:2]) // 18)
    marker_mask = (xx - local_marker_x) ** 2 + (yy - local_marker_y) ** 2 <= marker_radius**2
    if 0 <= local_marker_x < inner.w and 0 <= local_marker_y < inner.h:
        valid[marker_mask] = False

    distances = color_distance_lab(target_bgr, patch)
    distances[~valid] = np.iinfo(np.int32).max

    yy_min, xx_min = np.unravel_index(int(np.argmin(distances)), distances.shape)
    return inner.x + int(xx_min), inner.y + int(yy_min), int(distances[yy_min, xx_min])


def find_marker_point(image: np.ndarray, spectrum: Box) -> tuple[int, int]:
    patch = image[spectrum.y : spectrum.y + spectrum.h, spectrum.x : spectrum.x + spectrum.w]
    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    white = ((hsv[:, :, 1] < 45) & (hsv[:, :, 2] > 185)).astype(np.uint8)
    white = cv2.morphologyEx(white, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))

    candidates = []
    for box in connected_components(white):
        ratio = box.w / max(1, box.h)
        if 20 <= box.w <= spectrum.w * 0.25 and 20 <= box.h <= spectrum.h * 0.35 and 0.45 <= ratio <= 1.6:
            candidates.append(box)

    if not candidates:
        return spectrum.center

    marker = max(candidates, key=lambda b: b.area)
    return spectrum.x + marker.x + marker.w // 2, spectrum.y + marker.y + marker.h // 2


def marker_inner_color(image: np.ndarray, marker: tuple[int, int], fallback_bgr: np.ndarray) -> np.ndarray:
    h, w = image.shape[:2]
    radius = max(10, min(h, w) // 75)
    x1 = max(0, marker[0] - radius)
    x2 = min(w, marker[0] + radius + 1)
    y1 = max(0, marker[1] - radius)
    y2 = min(h, marker[1] + radius + 1)
    patch = image[y1:y2, x1:x2]
    if patch.size == 0:
        return fallback_bgr

    hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
    not_white_outline = ~((hsv[:, :, 1] < 45) & (hsv[:, :, 2] > 185))
    yy, xx = np.ogrid[: patch.shape[0], : patch.shape[1]]
    cy = patch.shape[0] // 2
    cx = patch.shape[1] // 2
    circle = (yy - cy) ** 2 + (xx - cx) ** 2 <= radius**2
    mask = not_white_outline & circle
    if np.count_nonzero(mask) < 12:
        return fallback_bgr

    return np.median(patch[mask].reshape(-1, 3), axis=0).astype(np.uint8)


def parse_region(region: str) -> tuple[float, float, float, float]:
    parts = [float(part.strip()) for part in region.split(",")]
    if len(parts) != 4:
        raise ValueError("--round-region must be x1,y1,x2,y2")
    x1, y1, x2, y2 = parts
    if not (0 <= x1 < x2 <= 1 and 0 <= y1 < y2 <= 1):
        raise ValueError("--round-region values must be normalized ratios in increasing order")
    return x1, y1, x2, y2


def round_text_signature(image: np.ndarray, args: argparse.Namespace) -> np.ndarray:
    h, w = image.shape[:2]
    x1r, y1r, x2r, y2r = parse_region(args.round_region)
    x1 = int(w * x1r)
    x2 = int(w * x2r)
    y1 = int(h * y1r)
    y2 = int(h * y2r)
    crop = image[y1:y2, x1:x2]
    if crop.size == 0:
        return np.zeros((1, 1), dtype=np.uint8)

    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (3, 3), 0)
    edges = cv2.Canny(gray, 80, 160)
    return cv2.resize(edges, (96, 48), interpolation=cv2.INTER_AREA)


def signature_diff(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
    return float(np.mean(cv2.absdiff(a, b)))


def clamp_point(x: int, y: int, box: Box, margin: int = 24) -> tuple[int, int]:
    return (
        max(box.x + margin, min(box.x + box.w - margin, int(x))),
        max(box.y + margin, min(box.y + box.h - margin, int(y))),
    )


def clamp_to_image(x: float, y: float, image: np.ndarray, margin: int = 4) -> tuple[int, int]:
    h, w = image.shape[:2]
    return (
        max(margin, min(w - margin, int(round(x)))),
        max(margin, min(h - margin, int(round(y)))),
    )


def drag_endpoint(marker: tuple[int, int], dx: float, dy: float, image: np.ndarray, spectrum: Box, args: argparse.Namespace) -> tuple[int, int]:
    if args.drag_mode == "map":
        end_x = marker[0] - dx
        end_y = marker[1] - dy
    else:
        end_x = marker[0] + dx
        end_y = marker[1] + dy

    if args.endpoint_clamp == "spectrum":
        return clamp_point(end_x, end_y, spectrum, args.edge_margin)
    return clamp_to_image(end_x, end_y, image)


def draw_debug(
    image: np.ndarray,
    answer: Box,
    spectrum: Box,
    point: tuple[int, int],
    out_path: Path,
    select: Box | None = None,
) -> None:
    debug = image.copy()
    cv2.rectangle(debug, (answer.x, answer.y), (answer.x + answer.w, answer.y + answer.h), (0, 255, 0), 3)
    if select:
        cv2.rectangle(debug, (select.x, select.y), (select.x + select.w, select.y + select.h), (0, 128, 255), 3)
    cv2.rectangle(debug, (spectrum.x, spectrum.y), (spectrum.x + spectrum.w, spectrum.y + spectrum.h), (255, 0, 0), 3)
    cv2.drawMarker(debug, point, (0, 255, 255), markerType=cv2.MARKER_CROSS, markerSize=35, thickness=4)
    cv2.imwrite(str(out_path), debug)


def solve_visible_once(args: argparse.Namespace, round_index: int) -> tuple[int, int, int]:
    image = capture_screen(args)
    answer = find_answer_box(image)
    spectrum = find_spectrum_box(image)
    target = median_color(image, answer)
    x, y, score = best_spectrum_point(image, spectrum, target)

    if args.debug_dir:
        debug_dir = Path(args.debug_dir)
        debug_dir.mkdir(parents=True, exist_ok=True)
        draw_debug(image, answer, spectrum, (x, y), debug_dir / f"round_{round_index:02d}.png")

    if not args.dry_run:
        tap(args, x, y)
    return x, y, score


def current_selection(args: argparse.Namespace) -> tuple[np.ndarray, Box, Box, Box, tuple[int, int], np.ndarray, np.ndarray, int]:
    image = capture_screen(args)
    args.last_round_signature = round_text_signature(image, args)
    answer, select = find_swatch_boxes(image)
    spectrum = find_spectrum_box(image)
    marker = find_marker_point(image, spectrum)
    target = median_color(image, answer)
    args.last_target_bgr = target
    select_color = median_color(image, select)
    pin_color = marker_inner_color(image, marker, select_color)
    return image, answer, select, spectrum, marker, target, pin_color, lab_score(target, pin_color)


def wait_for_next_round(args: argparse.Namespace, previous_signature: np.ndarray, previous_target: np.ndarray) -> None:
    if args.image or args.next_round_wait <= 0:
        return

    time.sleep(args.min_round_delay)
    if args.round_detect == "fixed":
        return

    deadline = time.perf_counter() + args.next_round_wait
    while time.perf_counter() < deadline:
        try:
            image = capture_screen(args)
            signature = round_text_signature(image, args)
            round_changed = args.round_detect in ("text", "hybrid") and signature_diff(previous_signature, signature) >= args.round_text_change

            # Fallback: if the answer color changes substantially, this is also a new round.
            answer_changed = False
            if args.round_detect in ("answer", "hybrid"):
                try:
                    answer = find_answer_box(image)
                    target = median_color(image, answer)
                    answer_changed = lab_score(previous_target, target) > args.round_change_score
                except RuntimeError:
                    pass

            if round_changed or answer_changed:
                return
        except RuntimeError:
            pass
        time.sleep(args.round_poll)


def solve_track_once(args: argparse.Namespace, round_index: int) -> tuple[int, int, int]:
    deadline = time.perf_counter() + args.time_limit
    image, answer, select, spectrum, marker, target, selected, best_score = current_selection(args)
    best_marker = marker
    step = args.initial_step
    tries = 0

    if args.debug_dir:
        debug_dir = Path(args.debug_dir)
        debug_dir.mkdir(parents=True, exist_ok=True)
        draw_debug(image, answer, spectrum, marker, debug_dir / f"round_{round_index:02d}_start.png", select)

    while time.perf_counter() < deadline and tries < args.max_moves and step >= args.min_step:
        improved = False
        directions = [(step, 0), (-step, 0), (0, step), (0, -step), (step, step), (-step, step), (step, -step), (-step, -step)]

        for dx, dy in directions:
            if time.perf_counter() >= deadline or tries >= args.max_moves:
                break

            x2, y2 = clamp_point(best_marker[0] + dx, best_marker[1] + dy, spectrum)
            if (x2, y2) == best_marker:
                continue

            tries += 1
            if not args.dry_run:
                drag(args, best_marker[0], best_marker[1], x2, y2, args.drag_ms)
                time.sleep(args.settle)

            image, answer, select, spectrum, marker, target, selected, score = current_selection(args)
            if score < best_score:
                best_score = score
                best_marker = marker
                improved = True
                if best_score <= args.target_score:
                    if args.debug_dir:
                        draw_debug(
                            image,
                            answer,
                            spectrum,
                            best_marker,
                            Path(args.debug_dir) / f"round_{round_index:02d}_done.png",
                            select,
                        )
                    return best_marker[0], best_marker[1], best_score
                break

            # Move back before probing the next direction.
            if not args.dry_run:
                drag(args, marker[0], marker[1], best_marker[0], best_marker[1], args.drag_ms)
                time.sleep(args.settle)

        if not improved:
            step //= 2

    if args.debug_dir:
        draw_debug(image, answer, spectrum, best_marker, Path(args.debug_dir) / f"round_{round_index:02d}_end.png", select)
    return best_marker[0], best_marker[1], best_score


def solve_chase_once(args: argparse.Namespace, round_index: int) -> tuple[int, int, int]:
    deadline = time.perf_counter() + args.time_limit
    last_point = (0, 0)
    last_score = 10**9

    for move_index in range(args.chase_moves):
        if time.perf_counter() >= deadline:
            break

        image, answer, select, spectrum, marker, target, selected, selected_score = current_selection(args)
        chase_x, chase_y, visible_score = best_spectrum_point(image, spectrum, target)
        chase_point = clamp_point(chase_x, chase_y, spectrum, args.edge_margin)
        last_point = chase_point
        last_score = min(selected_score, visible_score)

        if args.debug_dir:
            debug_dir = Path(args.debug_dir)
            debug_dir.mkdir(parents=True, exist_ok=True)
            draw_debug(
                image,
                answer,
                spectrum,
                chase_point,
                debug_dir / f"round_{round_index:02d}_chase_{move_index + 1:02d}.png",
                select,
            )

        if selected_score <= args.target_score or visible_score <= args.target_score:
            if not args.dry_run and visible_score < selected_score:
                drag(args, marker[0], marker[1], chase_point[0], chase_point[1], args.drag_ms)
            return chase_point[0], chase_point[1], last_score

        distance = abs(chase_point[0] - marker[0]) + abs(chase_point[1] - marker[1])
        if distance <= args.min_step:
            break

        if not args.dry_run:
            drag(args, marker[0], marker[1], chase_point[0], chase_point[1], args.drag_ms)
            time.sleep(args.settle)

    return last_point[0], last_point[1], last_score


def solve_direct_once(args: argparse.Namespace, round_index: int) -> tuple[int, int, int]:
    deadline = time.perf_counter() + args.time_limit
    last_point = (0, 0)
    last_score = 10**9

    for move_index in range(1, args.direct_moves + 1):
        if time.perf_counter() >= deadline:
            break

        image, answer, select, spectrum, marker, target, pin_color, pin_score = current_selection(args)
        last_score = pin_score
        if pin_score <= args.target_score:
            last_point = marker
            break

        target_h, target_l, target_s = hls_color(target)
        pin_h, pin_l, pin_s = hls_color(pin_color)
        hue_per_px = estimate_hue_degrees_per_pixel(image, spectrum, marker)
        lightness_per_px = estimate_lightness_per_pixel(image, spectrum, marker)

        if target_s < args.gray_saturation or pin_s < args.gray_saturation:
            dx = 0.0
        else:
            dx = circular_hue_delta(target_h, pin_h) / hue_per_px
        dy = (target_l - pin_l) / lightness_per_px

        max_dx = spectrum.w * args.max_drag_widths
        max_dy = spectrum.h * args.max_drag_heights
        dx = max(-max_dx, min(max_dx, dx))
        dy = max(-max_dy, min(max_dy, dy))
        point = drag_endpoint(marker, dx, dy, image, spectrum, args)
        last_point = point

        visible_x, visible_y, visible_score = best_spectrum_point_for_drag(image, spectrum, target, marker)

        if args.debug_dir:
            debug_dir = Path(args.debug_dir)
            debug_dir.mkdir(parents=True, exist_ok=True)
            draw_debug(image, answer, spectrum, point, debug_dir / f"round_{round_index:02d}_direct_{move_index:02d}.png", select)
            print(
                "direct "
                f"round={round_index} move={move_index} "
                f"target_hls=({target_h:.1f},{target_l:.1f},{target_s:.1f}) "
                f"pin_hls=({pin_h:.1f},{pin_l:.1f},{pin_s:.1f}) "
                f"marker=({marker[0]},{marker[1]}) "
                f"target_point=({point[0]},{point[1]}) "
                f"delta=({dx:.1f},{dy:.1f}) "
                f"drag_mode={args.drag_mode} "
                f"scale=({hue_per_px:.4f},{lightness_per_px:.4f}) "
                f"pin_score={pin_score} visible_best=({visible_x},{visible_y},{visible_score})",
                flush=True,
            )

        if abs(point[0] - marker[0]) + abs(point[1] - marker[1]) < args.min_direct_move:
            break

        if not args.dry_run:
            drag(args, marker[0], marker[1], point[0], point[1], args.drag_ms)
            time.sleep(args.direct_settle)

        if args.image:
            break

    return last_point[0], last_point[1], last_score


def main() -> int:
    parser = argparse.ArgumentParser(description="ADB color picker solver for the KakaoTalk mini-game screen.")
    parser.add_argument("--adb", default=default_adb_path(), help="Path to adb.exe, or set ADB env var.")
    parser.add_argument("--device", default="", help="ADB serial if multiple devices are connected.")
    parser.add_argument("--image", default="", help="Use a local screenshot instead of ADB capture, for debugging.")
    parser.add_argument("--mode", choices=("direct", "chase", "track", "visible"), default="direct")
    parser.add_argument("--rounds", type=int, default=5)
    parser.add_argument("--delay", type=float, default=0.08, help="Delay after each round, in seconds.")
    parser.add_argument("--dry-run", action="store_true", help="Detect only; do not tap.")
    parser.add_argument("--debug-dir", default="", help="Save annotated screenshots for tuning.")
    parser.add_argument("--time-limit", type=float, default=2.7, help="Max seconds to spend inside one round.")
    parser.add_argument("--initial-step", type=int, default=120, help="Initial drag probe size in pixels.")
    parser.add_argument("--min-step", type=int, default=12, help="Smallest drag probe size in pixels.")
    parser.add_argument("--max-moves", type=int, default=18)
    parser.add_argument("--chase-moves", type=int, default=4, help="Max direct color-recognition jumps per round.")
    parser.add_argument("--edge-margin", type=int, default=24, help="Keep chase drags inside the spectrum by this many pixels.")
    parser.add_argument("--drag-ms", type=int, default=120)
    parser.add_argument("--settle", type=float, default=0.015)
    parser.add_argument("--target-score", type=int, default=120)
    parser.add_argument("--gray-saturation", type=float, default=18.0, help="Ignore hue movement below this HLS saturation.")
    parser.add_argument("--max-drag-widths", type=float, default=2.5, help="Maximum direct horizontal movement in visible spectrum widths.")
    parser.add_argument("--max-drag-heights", type=float, default=2.5, help="Maximum direct vertical movement in visible spectrum heights.")
    parser.add_argument("--direct-moves", type=int, default=4, help="Max direct correction drags inside one round.")
    parser.add_argument("--direct-settle", type=float, default=0.08, help="Pause after each direct correction drag before reading pin color again.")
    parser.add_argument("--min-direct-move", type=int, default=8, help="Stop correcting if the next drag would be shorter than this many pixels.")
    parser.add_argument(
        "--drag-mode",
        choices=("pin", "map"),
        default="map",
        help="Use pin if the pin moves with the finger; use map if the color map moves under a mostly fixed pin.",
    )
    parser.add_argument(
        "--endpoint-clamp",
        choices=("spectrum", "screen"),
        default="spectrum",
        help="Keep swipe endpoint inside the color map, or allow it anywhere on screen.",
    )
    parser.add_argument(
        "--round-detect",
        choices=("hybrid", "fixed", "text", "answer"),
        default="hybrid",
        help="How to wait between rounds. hybrid uses text and answer-color changes.",
    )
    parser.add_argument("--next-round-wait", type=float, default=2.9, help="Wait up to this many seconds for the next round label/screen change.")
    parser.add_argument("--min-round-delay", type=float, default=0.35, help="Minimum pause after a drag before checking the next round.")
    parser.add_argument("--round-poll", type=float, default=0.035, help="Polling interval while waiting for the next round.")
    parser.add_argument("--round-change-score", type=int, default=350, help="LAB score threshold for detecting a changed answer color.")
    parser.add_argument(
        "--round-region",
        default="0.08,0.16,0.92,0.44",
        help="Normalized x1,y1,x2,y2 region containing the changing round label/top text.",
    )
    parser.add_argument("--round-text-change", type=float, default=3.0, help="Edge-difference threshold for detecting changed round text.")
    args = parser.parse_args()
    if args.image:
        args.dry_run = True
        args.rounds = 1

    for i in range(1, args.rounds + 1):
        started = time.perf_counter()
        if args.mode == "visible":
            x, y, score = solve_visible_once(args, i)
        elif args.mode == "direct":
            x, y, score = solve_direct_once(args, i)
        elif args.mode == "chase":
            x, y, score = solve_chase_once(args, i)
        else:
            x, y, score = solve_track_once(args, i)
        elapsed = time.perf_counter() - started
        print(f"round={i} point=({x},{y}) lab_score={score} elapsed={elapsed:.3f}s", flush=True)
        previous_target = getattr(args, "last_target_bgr", None)
        previous_signature = getattr(args, "last_round_signature", None)
        if i < args.rounds and previous_target is not None and previous_signature is not None:
            wait_for_next_round(args, previous_signature, previous_target)
        time.sleep(args.delay)

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        sys.stderr.write(exc.output.decode("utf-8", errors="replace"))
        raise

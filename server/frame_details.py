"""Depth silhouettes and composition references for objects that coarse depth may miss."""

import cv2
import numpy as np
from PIL import Image


def content_rows(lab, depth):
    """Ignore flat border panels separated from the scene by a full-width edge."""
    height = len(depth)
    if height < 32:
        return 0, height
    step = np.max(cv2.absdiff(lab[2:], lab[:-2]), axis=2)
    separators = np.flatnonzero(np.mean(step > 18, axis=1) > .72) + 1
    start, end = 0, height
    for y in separators:
        if height * .02 < y < height * .22 and np.ptp(np.percentile(depth[:y], (3, 97))) < 22:
            start = int(y + 1)
        if height * .78 < y < height * .98 and np.ptp(np.percentile(depth[y:], (3, 97))) < 22:
            end = int(y)
            break
    return start, end


def object_regions(lab, depth, bounds):
    height, width = lab.shape[:2]
    area = width * height
    min_area = max(16, round(area * .00006))
    max_area = round(area * .018)
    if max_area < min_area or min(height, width) < 8:
        return []
    left_edge, top_edge, right_edge, bottom_edge = bounds

    # Stable regions in luminance and both colour channels also find objects that
    # differ from the background in hue alone. Work only on their local masks.
    detector = cv2.MSER_create(6, min_area, max_area, .20, .30)
    candidates = []
    seen = set()
    for channel in cv2.split(lab):
        regions, boxes = detector.detectRegions(channel)
        for points, box in zip(regions, boxes):
            x, y, w, h = map(int, box)
            box_area = w * h
            if (min(w, h) < 5 or max(w, h) > 6 * min(w, h) or box_area > area * .033
                    or len(points) < .30 * box_area or x <= left_edge or y <= top_edge
                    or x + w >= right_edge or y + h >= bottom_edge):
                continue
            signature = (x, y, w, h, len(points) // max(1, box_area // 8))
            if signature in seen:
                continue
            seen.add(signature)
            pad = max(3, min(9, round(min(w, h) / 4)))
            left, top = max(0, x - pad), max(0, y - pad)
            sample = lab[top:y + h + pad, left:x + w + pad]
            mask = np.zeros(sample.shape[:2], np.uint8)
            mask[points[:, 1] - top, points[:, 0] - left] = 255
            contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            cv2.drawContours(mask, contours, -1, 255, cv2.FILLED)
            local = mask[y - top:y - top + h, x - left:x - left + w]
            if np.ptp(np.percentile(depth[y:y + h, x:x + w][local > 0], (5, 95))) > 24:
                continue  # The depth model already resolves this part of the set.
            ring = cv2.dilate(mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * pad + 1,) * 2)) - mask
            inside, outside = cv2.mean(sample, mask)[:3], cv2.mean(sample, ring)[:3]
            contrast = np.linalg.norm((np.subtract(inside, outside)) * [.8, 1., 1.])
            if contrast < 26:
                continue
            # A real outline separates its subject from most of its perimeter.
            # A patch on a wall often contrasts strongly on just one side.
            perimeter = np.linalg.norm((sample[ring > 0] - inside) * [.8, 1., 1.], axis=1)
            contrast = min(contrast, np.percentile(perimeter, 20) * 1.25)
            score = contrast * min(1., (len(points) / (.0018 * area)) ** .45)
            if score >= 30:
                candidates.append((score, (x, y, w, h), local.copy()))

    # Overlapping levels of the same extremal region describe one silhouette.
    selected = []
    for score, box, mask in sorted(candidates, key=lambda item: item[0], reverse=True):
        x, y, w, h = box
        for (left, top, other_w, other_h), _, _ in selected:
            overlap_w = max(0, min(x + w, left + other_w) - max(x, left))
            overlap_h = max(0, min(y + h, top + other_h) - max(y, top))
            if overlap_w * overlap_h > .5 * min(w * h, other_w * other_h):
                break
        else:
            selected.append((box, mask, min(1., (score - 22) / 50)))
            if len(selected) == 16:
                break
    return selected


def object_sheet(frame, work_size, regions):
    # Show the strongest isolated subjects enlarged. Keep the background and
    # unrelated surface fragments out of this appearance reference.
    threshold = max(.25, regions[0][2] * .8)
    subjects = [(box, mask) for box, mask, strength in regions if strength >= threshold][:6]
    if not subjects:
        return None, ()
    columns = min(3, len(subjects))
    tile = 384
    sheet = Image.new('RGB', (columns * tile, ((len(subjects) + columns - 1) // columns) * tile), (126, 126, 126))
    placements = []
    width, height = work_size
    for index, ((x, y, w, h), mask) in enumerate(subjects):
        box = (round(x * frame.width / width), round(y * frame.height / height),
               round((x + w) * frame.width / width), round((y + h) * frame.height / height))
        crop = frame.crop(box)
        scale = (tile - 48) / max(crop.size)
        size = tuple(max(1, round(side * scale)) for side in crop.size)
        crop = crop.resize(size, Image.Resampling.BICUBIC)
        alpha = Image.fromarray(mask).resize(size, Image.Resampling.LANCZOS)
        sheet.paste(crop, (index % columns * tile + (tile - size[0]) // 2,
                           index // columns * tile + (tile - size[1]) // 2), alpha)
        placements.append(((x + w / 2) / width, (y + h / 2) / height, w / width, h / height))
    return sheet, tuple(placements)


def scene_overview(thumb, bounds):
    """Keep the composition legible across occlusions while suppressing surface textures."""
    width, height = thumb.size
    left, top, _, _ = bounds
    visible = thumb.crop(bounds)
    scale = min(1., 720 / max(width, height))
    size = (max(1, round(visible.width * scale)), max(1, round(visible.height * scale)))
    small = np.asarray(visible.resize(size, Image.Resampling.LANCZOS))
    if min(size) >= 8:
        small = cv2.pyrMeanShiftFiltering(small, 5, 26, maxLevel=1)
    # Broad colour bands preserve heads, clothing and props at their original
    # locations. Neutral margins keep overlay removal from shifting anything.
    flat = ((small.astype(np.uint16) + 6) // 12 * 12).clip(0, 255).astype(np.uint8)
    canvas = Image.new('RGB', (max(1, round(width * scale)), max(1, round(height * scale))), (126, 126, 126))
    canvas.paste(Image.fromarray(flat), (round(left * scale), round(top * scale)))
    return canvas, np.ptp(flat.reshape(-1, 3), axis=0).max() >= 24


def colour_regions(lab, bounds):
    left, top, right, bottom = bounds
    crop = lab[top:bottom, left:right, 1:].astype(np.float32)
    background = np.median(crop[::5, ::5].reshape(-1, 2), axis=0)
    chroma = np.linalg.norm(crop - background, axis=2)
    mask = np.uint8(chroma > 30) * 255
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)))
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    area = lab.shape[0] * lab.shape[1]
    regions = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        pixels = cv2.contourArea(contour)
        if (min(w, h) < 4 or max(w, h) > 5 * min(w, h) or w * h > .065 * area or
                pixels < max(12, .000035 * area, .24 * w * h) or
                x <= 1 or y <= 1 or x + w >= crop.shape[1] - 1 or y + h >= crop.shape[0] - 1):
            continue
        local = np.zeros((h, w), np.uint8)
        cv2.drawContours(local, [contour - (x, y)], -1, 255, cv2.FILLED)
        contrast = float(np.mean(chroma[y:y + h, x:x + w][local > 0]))
        pad = max(3, min(10, min(w, h) // 3))
        x0, y0 = max(0, x - pad), max(0, y - pad)
        sample = crop[y0:y + h + pad, x0:x + w + pad]
        surround = np.zeros(sample.shape[:2], np.uint8)
        surround[y - y0:y - y0 + h, x - x0:x - x0 + w] = local
        ring = cv2.dilate(surround, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * pad + 1,) * 2)) - surround
        chroma_jump = np.linalg.norm(np.mean(sample[surround > 0], axis=0) - np.mean(sample[ring > 0], axis=0))
        if chroma_jump < 20:
            continue
        contrast = min(contrast, chroma_jump * 1.5)
        strength = min(1., contrast / 50) * min(1., (pixels / (.0006 * area)) ** .3)
        regions.append(((x + left, y + top, w, h), local, strength))
    return regions


def focus_details(lab, bounds, regions):
    left, top, right, bottom = bounds
    height, width = lab.shape[:2]
    has_panel = bounds != (0, 0, width, height)
    candidates = []
    for box, mask, strength in regions:
        x, y, w, h = box
        if (y + h < top + .08 * (bottom - top) or
                y + h > bottom - .012 * (bottom - top) or max(w, h) > 4.5 * min(w, h)):
            continue
        # Do not magnify a tiny reticle sitting on the optical centre of a
        # framed viewport. The overview still contains the object behind it.
        if (has_panel and max(w, h) < .05 * min(width, height) and
                abs(2 * x + w - left - right) < .016 * width and abs(2 * y + h - top - bottom) < .016 * height):
            continue
        colour = np.median(lab[y:y + h, x:x + w][mask > 0], axis=0)
        saturation = min(1., np.linalg.norm(colour[1:] - 128) / 40)
        score = strength * (.45 + .55 * saturation)
        if score >= .28:
            candidates.append((box, score))

    # Grow each detail into a view of its surroundings and group overlapping
    # views. Several parts of the same person must not become separate cutouts.
    chosen = []
    best = max((score for _, score in candidates), default=0.)
    for (x, y, w, h), score in sorted(candidates, key=lambda item: item[1], reverse=True):
        if score < best * .45:
            break
        px = max(6, round(.6 * w), round(.4 * h))
        py = max(6, round(.6 * h), round(.22 * w))
        x0, y0, x1, y1 = max(left, x - px), max(top, y - py), min(right, x + w + px), min(bottom, y + h + py)
        for index, (u, v, a, b) in enumerate(chosen):
            overlap = max(0, min(x1, a) - max(x0, u)) * max(0, min(y1, b) - max(y0, v))
            if overlap > .38 * min((x1 - x0) * (y1 - y0), (a - u) * (b - v)):
                chosen[index] = (min(x0, u), min(y0, v), max(x1, a), max(y1, b))
                break
        else:
            if len(chosen) < 4:
                chosen.append((x0, y0, x1, y1))
    return chosen


def composition_sheet(thumb, lab, bounds, regions):
    overview, has_content = scene_overview(thumb, bounds)
    details = focus_details(lab, bounds, [*regions, *colour_regions(lab, bounds)])
    if not details:
        return (overview, ()) if has_content else (None, ())
    # The overview stays in one piece even when the detector splits the same
    # subject into several details or finds only the object in front of it.
    columns = min(2, len(details))
    tile = min(248, max(1, overview.width // columns))
    sheet = Image.new('RGB', (overview.width, overview.height + 6 + ((len(details) + columns - 1) // columns) * tile),
                      (126, 126, 126))
    sheet.paste(overview)
    placements = []
    for index, (x, y, x1, y1) in enumerate(details):
        w, h = x1 - x, y1 - y
        scale = max(1, tile - 12) / max(w, h)
        size = (max(1, round(w * scale)), max(1, round(h * scale)))
        crop = np.asarray(thumb.crop((x, y, x1, y1)))
        crop = Image.fromarray(cv2.bilateralFilter(crop, 7, 29, 5)).resize(size, Image.Resampling.BICUBIC)
        col = (sheet.width - columns * tile) // 2 + (index % columns) * tile
        row = overview.height + 6 + (index // columns) * tile
        sheet.paste(crop, (col + (tile - size[0]) // 2, row + (tile - size[1]) // 2))
        placements.append(((x + w / 2) / thumb.width, (y + h / 2) / thumb.height, w / thumb.width, h / thumb.height))
    return sheet, tuple(placements)


def small_object_guides(frame, depth, overview=True):
    thumb = frame.copy()
    thumb.thumbnail((960, 960), Image.Resampling.LANCZOS)
    lab = cv2.cvtColor(cv2.bilateralFilter(np.asarray(thumb), 7, 28, 5), cv2.COLOR_RGB2LAB)
    relative = np.asarray(depth.resize(thumb.size, Image.Resampling.BILINEAR))
    top, bottom = content_rows(lab, relative)
    left, right = content_rows(lab.transpose(1, 0, 2), relative.T)
    bounds = (left, top, right, bottom)
    regions = object_regions(lab, relative, bounds)
    if not regions and not overview:
        return depth, None, ()

    guide = np.asarray(depth).copy()
    sx, sy = depth.width / thumb.width, depth.height / thumb.height
    for (x, y, w, h), mask, strength in regions:
        # Lift a rounded silhouette out of the surrounding plane. Retain only
        # coarse internal shading, so surface textures cannot imprint on the set.
        bordered = cv2.copyMakeBorder(mask, 1, 1, 1, 1, cv2.BORDER_CONSTANT)
        distance = cv2.distanceTransform(bordered, cv2.DIST_L2, 5)[1:-1, 1:-1]
        relief = np.sqrt(np.minimum(distance / max(2., min(w, h) * .15), 1.))
        light = cv2.GaussianBlur(lab[y:y + h, x:x + w, 0], (0, 0), max(1., min(w, h) / 18))
        lo, hi = np.percentile(light[mask > 0], (5, 95))
        shading = np.clip((light.astype(np.float32) - lo) / max(24., hi - lo), 0., 1.)
        left, top = round(x * sx), round(y * sy)
        patch = guide[top:round((y + h) * sy), left:round((x + w) * sx)]
        size = (patch.shape[1], patch.shape[0])
        alpha = cv2.resize(mask, size, interpolation=cv2.INTER_LINEAR).astype(np.float32) * (strength / 255)
        shape = cv2.resize(32 + 46 * relief + 45 * shading, size, interpolation=cv2.INTER_LINEAR)
        level = float(np.median(patch))
        # Leave headroom for relief even on the nearest (brightest) planes.
        raised = min(180., level) + shape * min(1., (255 - min(180., level)) / 115)
        patch[:] = np.uint8(np.clip(patch * (1 - alpha) + raised * alpha, 0, 255))
    if overview:
        sheet, placements = composition_sheet(thumb, lab, bounds, regions)
    else:
        sheet, placements = object_sheet(frame, thumb.size, regions)
    return (Image.fromarray(guide) if regions else depth), sheet, placements

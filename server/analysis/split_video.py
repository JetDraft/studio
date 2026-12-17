"""Local TransNetV2 inference and lossless RGB-frame export. No network calls."""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
MODEL_SHA = "834b10f25ae9e1b4e4f2652fe2843bd2b1388057a435d68b7c52635578fcc04d"
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"


def log(message):
    print(message, flush=True)


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_csv(path, rows, fields=None):
    if fields is None:
        fields = list(rows[0]) if rows else []
    with path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def decode_small(source):
    small, rows = [], []
    with av.open(str(source)) as container:
        if not container.streams.video:
            raise ValueError("No video stream found")
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        stream.codec_context.thread_count = 4
        rate = float(stream.average_rate) if stream.average_rate else None
        meta = {
            "codec": stream.codec_context.name,
            "declared_frames": stream.frames,
            "average_rate": str(stream.average_rate),
            "time_base": str(stream.time_base),
            "rotation_metadata": stream.metadata.get("rotate"),
        }
        first_time = None
        for index, frame in enumerate(container.decode(stream)):
            if frame.pts is not None:
                raw_time = float(frame.pts * frame.time_base)
            elif rate:
                raw_time = index / rate
            else:
                raise ValueError("Video has neither frame timestamps nor an average frame rate")
            if first_time is None:
                first_time = raw_time
            rows.append({
                "frame": index, "pts": frame.pts, "time_base": str(frame.time_base),
                "time_s": raw_time - first_time,
                "duration_s": float(frame.duration * frame.time_base) if frame.duration else (1 / rate if rate else 0),
                "width": frame.width, "height": frame.height,
            })
            small.append(frame.reformat(width=48, height=27, format="rgb24").to_ndarray())
            if (index + 1) % 250 == 0:
                log(f"Decode: {index + 1} frames")
    if not rows:
        raise ValueError("Video contains no decoded frames")
    for left, right in zip(rows, rows[1:]):
        delta = right["time_s"] - left["time_s"]
        if delta > 0:
            left["duration_s"] = delta
    meta.update({"decoded_frames": len(rows), "duration_s": rows[-1]["time_s"] + rows[-1]["duration_s"],
                 "first_frame_time_s": first_time})
    return np.stack(small), rows, meta


class Detector:
    def __init__(self, device="auto"):
        import torch
        sys.path.insert(0, str(ROOT / "vendor"))
        from transnetv2_pytorch import TransNetV2

        weights = ROOT / "models" / "transnetv2.pth"
        if not weights.is_file():
            raise FileNotFoundError("Model is missing. Run prepare_model.py during installation.")
        if sha256_file(weights) != MODEL_SHA:
            raise RuntimeError("Model checksum mismatch")
        self.torch = torch
        torch.set_num_threads(4)
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA is unavailable in this Python environment")
        self.device = device
        self.model = TransNetV2()
        self.model.load_state_dict(torch.load(weights, map_location="cpu", weights_only=True))
        self.model.eval().to(device)
        self.info = {"torch": torch.__version__, "device": device, "model_sha256": MODEL_SHA,
                     "parameters": sum(p.numel() for p in self.model.parameters())}
        if device == "cuda":
            torch.cuda.reset_peak_memory_stats()
            self.info["gpu"] = torch.cuda.get_device_name()
        log("Model ready: " + str(self.info))

    def predict(self, frames):
        if frames.dtype != np.uint8 or frames.shape[1:] != (27, 48, 3) or not len(frames):
            raise ValueError("Expected nonempty uint8 RGB array [N,27,48,3]")
        n = len(frames)
        single, many = np.empty(n, np.float32), np.empty(n, np.float32)
        started = time.perf_counter()
        # Official overlap scheme: 100 input frames, keep central 50; pad with edge frames.
        with self.torch.inference_mode():
            for start in range(0, n, 50):
                indices = np.clip(np.arange(start - 25, start + 75), 0, n - 1)
                batch = self.torch.from_numpy(frames[indices][None]).to(self.device)
                logits, auxiliary = self.model(batch)
                count = min(50, n - start)
                single[start:start + count] = self.torch.sigmoid(logits[0, 25:25 + count, 0]).cpu().numpy()
                many[start:start + count] = self.torch.sigmoid(auxiliary["many_hot"][0, 25:25 + count, 0]).cpu().numpy()
                if start % 250 == 0 or start + count == n:
                    log(f"Inference: {start + count}/{n}")
        if not (np.isfinite(single).all() and np.isfinite(many).all()):
            raise RuntimeError("Non-finite model output")
        self.info["inference_seconds"] = time.perf_counter() - started
        if self.device == "cuda":
            self.info["peak_allocated_MiB"] = self.torch.cuda.max_memory_allocated() / 1024 ** 2
            self.info["peak_reserved_MiB"] = self.torch.cuda.max_memory_reserved() / 1024 ** 2
        return single, many


def positive_runs(scores, threshold):
    mask = np.r_[False, scores > threshold, False].astype(np.int8)
    changes = np.diff(mask)
    return list(zip(np.flatnonzero(changes == 1), np.flatnonzero(changes == -1)))


def find_cuts(scores, frames, threshold=0.5):
    """Partition every frame, including transitions. Never apply a minimum-shot filter."""
    if not 0 < threshold < 1:
        raise ValueError("Threshold must be between 0 and 1")
    differences = np.zeros(len(frames), np.float32)
    if len(frames) > 1:
        differences[1:] = np.abs(np.diff(frames.astype(np.int16), axis=0)).mean(axis=(1, 2, 3))
    selected = {}
    runs = positive_runs(scores, threshold)
    peaks = [int(a + np.argmax(scores[a:b])) for a, b in runs]
    for position, (a, b) in enumerate(runs):
        peak = peaks[position]
        if (a == 0 and b == len(frames)) or peak + 1 >= len(frames):
            continue
        if b - a <= 3:
            # The upstream parser assigns its transition index to the preceding shot.
            # Refine a sharp transition using the strongest adjacent-frame change nearby.
            left = max(1, peak - 1)
            right = min(len(frames), peak + 4)
            if position:
                left = max(left, (peaks[position - 1] + peak + 2) // 2 + 1)
            if position + 1 < len(peaks):
                right = min(right, (peak + peaks[position + 1] + 2) // 2 + 1)
            candidates = np.arange(left, right)
            if not len(candidates):
                continue
            cut = int(candidates[np.argmax(differences[candidates])])
            method = "local_adjacent_difference_near_model_peak"
        else:
            # A dissolve has no unique cut frame. Keep all frames; use the midpoint.
            cut = int((a + b) // 2)
            method = "wide_transition_midpoint"
        if not 0 < cut < len(frames):
            continue
        item = {"first_frame_of_new_shot": cut, "model_peak_frame": peak,
                "model_score": float(scores[peak]), "candidate_start": int(a),
                "candidate_end_exclusive": int(b), "assignment": method}
        if cut not in selected or selected[cut]["model_score"] < item["model_score"]:
            selected[cut] = item
    return [selected[k] for k in sorted(selected)]


def make_shots(n, cuts, rows):
    boundaries = [0] + sorted({int(c["first_frame_of_new_shot"]) for c in cuts}) + [n]
    if any(b <= a for a, b in zip(boundaries, boundaries[1:])):
        raise ValueError("Invalid shot boundaries")
    shots = []
    for number, (a, b) in enumerate(zip(boundaries, boundaries[1:]), 1):
        shots.append({"shot": number, "start_frame": a, "end_frame_exclusive": b,
                      "frame_count": b - a, "start_s": rows[a]["time_s"],
                      "end_s": rows[b - 1]["time_s"] + rows[b - 1]["duration_s"],
                      "folder": f"plan_{number:03d}_f{a:06d}-{b - 1:06d}",
                      "very_short": b - a < 6})
    if sum(s["frame_count"] for s in shots) != n:
        raise RuntimeError("Incomplete frame partition")
    return shots


def save_frame(image, target):
    rgb_hash = hashlib.sha256(image.tobytes()).hexdigest()
    image.save(target, format="PNG", compress_level=3)
    return rgb_hash


def export_frames(source, output, shots, rows):
    by_frame = {}
    thumbs = {}
    for shot in shots:
        folder = output / shot["folder"]
        folder.mkdir()
        write_json(folder / "plan.json", shot)
        a, b = shot["start_frame"], shot["end_frame_exclusive"]
        for index in (a, (a + b - 1) // 2, b - 1):
            by_frame.setdefault(index, []).append(shot["shot"])
        thumbs[shot["shot"]] = []
    records, pending = [], []
    shot_index, count = 0, 0
    with ThreadPoolExecutor(max_workers=4) as executor, av.open(str(source)) as container:
        stream = container.streams.video[0]
        stream.thread_type = "AUTO"
        stream.codec_context.thread_count = 4
        for index, frame in enumerate(container.decode(stream)):
            if index >= len(rows) or frame.pts != rows[index]["pts"]:
                raise RuntimeError("Frame sequence changed between analysis and export")
            while index >= shots[shot_index]["end_frame_exclusive"]:
                shot_index += 1
            shot = shots[shot_index]
            relative = f"{shot['folder']}/frame_{index:06d}.png"
            image = frame.to_image().convert("RGB")
            if image.size != (rows[index]["width"], rows[index]["height"]):
                raise RuntimeError("Unexpected decoded image dimensions")
            record = dict(rows[index], shot=shot["shot"], file=relative)
            records.append(record)
            pending.append((record, executor.submit(save_frame, image, output / relative)))
            if index in by_frame:
                thumb = image.copy()
                thumb.thumbnail((320, 240))
                for sid in by_frame[index]:
                    thumbs[sid].append((index, thumb.copy()))
            if len(pending) >= 8:
                saved, future = pending.pop(0)
                saved["rgb_sha256"] = future.result()
            count += 1
            if count % 100 == 0:
                log(f"Export: {count}/{len(rows)} PNG")
        for saved, future in pending:
            saved["rgb_sha256"] = future.result()
    if count != len(rows):
        raise RuntimeError(f"Incomplete export: {count} != {len(rows)}")
    write_csv(output / "frames.csv", records)
    preview = output / "previews"
    preview.mkdir()
    for sid, images in thumbs.items():
        sheet = Image.new("RGB", (320 * len(images), 266), "#151b26")
        draw = ImageDraw.Draw(sheet)
        for j, (index, image) in enumerate(images):
            sheet.paste(image, (j * 320 + (320 - image.width) // 2, (240 - image.height) // 2))
            draw.text((j * 320 + 8, 245), f"frame {index:06d}", fill="white")
        sheet.save(preview / f"plan_{sid:03d}.jpg", quality=87)
    return records


def verify_export(output, records):
    expected = {r["file"] for r in records}
    actual = {p.relative_to(output).as_posix() for p in output.glob("plan_*/frame_*.png")}
    if actual != expected or len(expected) != len(records):
        raise RuntimeError("Missing, repeated or unexpected exported frame files")
    for count, row in enumerate(records, 1):
        with Image.open(output / row["file"]) as image:
            image.load()
            if image.mode != "RGB" or image.size != (row["width"], row["height"]):
                raise RuntimeError(f"PNG format mismatch: {row['file']}")
            if hashlib.sha256(image.tobytes()).hexdigest() != row["rgb_sha256"]:
                raise RuntimeError(f"Pixel mismatch: {row['file']}")
        if count % 250 == 0:
            log(f"Verify: {count}/{len(records)} PNG")
    result = {"status": "passed", "frames_checked": len(records),
              "all_frames_present_once": True, "png_pixels_equal_decoded_rgb": True,
              "note": "This verifies export integrity, not shot-boundary accuracy."}
    write_json(output / "verification.json", result)
    return result


def write_report(output, manifest):
    cards = []
    for shot in manifest["shots"]:
        sid = shot["shot"]
        warning = " · Короткий план: проверьте границы" if shot["very_short"] else ""
        cards.append(f'<article><h2>План {sid:03d}{warning}</h2><p>'
                     f'{shot["start_s"]:.3f}–{shot["end_s"]:.3f} с · '
                     f'{shot["frame_count"]} кадров · {shot["start_frame"]}–{shot["end_frame_exclusive"] - 1}</p>'
                     f'<a href="{shot["folder"]}/"><img src="previews/plan_{sid:03d}.jpg" '
                     f'alt="Начало, середина и конец плана {sid}"></a></article>')
    page = '''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Планы видео — TransNetV2</title><style>body{font:16px system-ui;background:#10151e;color:#e9edf4;max-width:1100px;margin:32px auto;padding:0 20px}h1{font-size:28px}h2{font-size:20px}article{background:#1a2230;padding:18px;margin:18px 0;border-radius:12px}p{line-height:1.6;color:#becada}img{max-width:100%;height:auto}a{color:#88bdff}.note{border-left:4px solid #e7b761;padding:10px 16px}</style>'''
    page += '<h1>Автоматическое разделение на монтажные планы</h1><p>' + html.escape(manifest["source"]) + '</p>'
    page += f'<p>{len(manifest["shots"])} планов · {manifest["video"]["decoded_frames"]} кадров · порог {manifest["threshold"]}</p>'
    page += '<p class="note">Это результат модели, без ручной проверки границ. Пролёт камеры без склейки должен оставаться одним планом. Плавный переход делится условно; все его кадры сохранены. Номера кадров начинаются с 0. PNG находятся в папках plan_; миниатюры — отдельно.</p>'
    page += '<p><a href="manifest.json">Планы и параметры</a> · <a href="frames.csv">Кадры и таймкоды</a> · <a href="predictions.csv">Оценки модели</a> · <a href="verification.json">Проверка выгрузки</a></p>'
    page += ''.join(cards) + '</html>'
    (output / "report.html").write_text(page, encoding="utf-8")


def run(source, output, threshold=0.5, device="auto", analysis_only=False):
    source, output = Path(source).resolve(), Path(output).resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    if not 0 < threshold < 1:
        raise ValueError("Threshold must be between 0 and 1")
    output.mkdir(parents=True, exist_ok=False)
    started = time.perf_counter()
    manifest = {"status": "running", "source": str(source), "source_sha256": sha256_file(source),
                "threshold": threshold, "frame_index_base": 0, "intervals": "[start, end_exclusive)",
                "method": "TransNetV2 + local cut refinement", "shots": []}
    write_json(output / "manifest.json", manifest)
    try:
        t = time.perf_counter()
        frames, rows, metadata = decode_small(source)
        timings = {"decode_seconds": time.perf_counter() - t}
        t = time.perf_counter()
        detector = Detector(device)
        timings["model_load_seconds"] = time.perf_counter() - t
        single, many = detector.predict(frames)
        cuts = find_cuts(single, frames, threshold)
        shots = make_shots(len(frames), cuts, rows)
        log(f"Detected {len(shots)} plans ({len(cuts)} boundaries)")
        for cut in cuts:
            cut["time_s"] = rows[cut["first_frame_of_new_shot"]]["time_s"]
        write_csv(output / "predictions.csv", [
            {"frame": i, "time_s": rows[i]["time_s"], "single_score": float(single[i]), "many_score": float(many[i])}
            for i in range(len(frames))])
        write_csv(output / "cuts.csv", cuts, ["first_frame_of_new_shot", "time_s", "model_peak_frame", "model_score", "candidate_start", "candidate_end_exclusive", "assignment"])
        write_csv(output / "plans.csv", shots)
        manifest.update({"video": metadata, "model": detector.info, "shots": shots, "cuts": cuts,
                         "plan_count_at_thresholds": {str(v): 1 + len(find_cuts(single, frames, v)) for v in (0.3, 0.5, 0.7)}})
        del detector, frames
        if not analysis_only:
            t = time.perf_counter()
            records = export_frames(source, output, shots, rows)
            timings["export_seconds"] = time.perf_counter() - t
            t = time.perf_counter()
            manifest["verification"] = verify_export(output, records)
            timings["verification_seconds"] = time.perf_counter() - t
            write_report(output, manifest)
        if sha256_file(source) != manifest["source_sha256"]:
            raise RuntimeError("Source video changed during processing")
        timings["total_seconds"] = time.perf_counter() - started
        manifest.update({"status": "analysis_complete" if analysis_only else "complete", "timings": timings})
        write_json(output / "manifest.json", manifest)
        log(json.dumps({"output": str(output), "plans": len(shots), "frames": len(rows),
                        "model": manifest["model"], "timings": timings}, ensure_ascii=False, indent=2))
        return manifest
    except BaseException as error:
        manifest.update({"status": "incomplete", "error": str(error)})
        write_json(output / "manifest.json", manifest)
        raise


def main():
    parser = argparse.ArgumentParser(description="Offline TransNetV2: one folder of PNG frames per continuous shot")
    parser.add_argument("video", type=Path, nargs="?")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--threshold", type=float, default=0.5)
    parser.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto")
    parser.add_argument("--analysis-only", action="store_true")
    args = parser.parse_args()
    if args.video is None:
        from tkinter import Tk, filedialog
        root = Tk()
        root.withdraw()
        chosen = filedialog.askopenfilename(title="Выберите видео для разделения на планы", initialdir=str(ROOT.parent),
                                           filetypes=[("Видео", "*.mp4 *.mkv *.mov *.avi *.webm"), ("Все файлы", "*.*")])
        root.destroy()
        if not chosen:
            return
        args.video = Path(chosen)
    if args.output is None:
        args.output = args.video.parent / (args.video.stem + "_plans_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    run(args.video, args.output, args.threshold, args.device, args.analysis_only)


if __name__ == "__main__":
    main()

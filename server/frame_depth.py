"""Local relative depth maps shared by the keyframe preview and image providers."""

import hashlib
import os
import shutil
import tempfile
import threading
from collections import OrderedDict
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from urllib.request import urlopen

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError


MODEL_URL = ('https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/'
             '4472b7362082ad9968fee890ca0f1e5aca36b93d/onnx/model.onnx')
MODEL_SHA256 = 'afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c'


def model_digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def model_file(folder):
    path = folder / 'model.onnx'
    if path.is_file() and model_digest(path) == MODEL_SHA256:
        return path
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=folder, suffix='.part', delete=False) as temp:
        temporary = Path(temp.name)
    try:
        with urlopen(MODEL_URL, timeout=45) as response, temporary.open('wb') as stream:
            shutil.copyfileobj(response, stream)
        if model_digest(temporary) != MODEL_SHA256:
            raise OSError('Неверная контрольная сумма модели глубины.')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path


@dataclass
class DepthGuides:
    depth: bytes
    detailed: bytes | None = None
    objects: tuple[bytes, tuple] | None = None


class FrameDepth:
    def __init__(self, data):
        self.folder = data / 'models' / 'depth-anything-v2-small'
        self.session = None
        self.lock = threading.Lock()
        self.cache = OrderedDict()

    def picture(self, path, *, details=False):
        guides = self.guides(path, details)
        return guides.detailed if details else guides.depth

    def objects(self, path, *, overview=True):
        return self.guides(path, True, overview=overview).objects

    def guides(self, path, details, *, overview=True):
        stat = path.stat()
        cache_key = (path, stat.st_size, stat.st_mtime_ns, overview)
        with self.lock:
            cached = self.cache.get(cache_key)
            if cached and (not details or cached.detailed is not None):
                self.cache.move_to_end(cache_key)
                return cached
            try:
                with Image.open(path) as source:
                    frame = ImageOps.exif_transpose(source).convert('RGB')
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
                raise HTTPException(422, 'Для карты глубины нужно доступное изображение.') from error
            frame.thumbnail((1536, 1536), Image.Resampling.LANCZOS)
            if self.session is None:
                try:
                    import onnxruntime as ort
                    options = ort.SessionOptions()
                    options.intra_op_num_threads = min(4, os.cpu_count() or 1)
                    self.session = ort.InferenceSession(str(model_file(self.folder)), options,
                                                        providers=['CPUExecutionProvider'])
                except Exception as error:
                    raise HTTPException(503, 'Не удалось загрузить локальную модель глубины Depth Anything V2 Small. '
                                        'Проверьте установку onnxruntime и доступность весов модели.') from error
            if not cached:
                other_layout = self.cache.get((*cache_key[:-1], not overview))
                cached = DepthGuides(other_layout.depth if other_layout else jpeg(self.render(frame)))
            if details:
                from .frame_details import small_object_guides
                with Image.open(BytesIO(cached.depth)) as depth:
                    guide, sheet, placements = small_object_guides(frame, depth, overview)
                    cached.detailed = cached.depth if guide is depth else jpeg(guide)
                    cached.objects = (jpeg(sheet), placements) if sheet is not None else None
            self.cache[cache_key] = cached
            self.cache.move_to_end(cache_key)
            if len(self.cache) > 12:
                self.cache.popitem(last=False)
            return cached

    def render(self, frame):
        import cv2
        import numpy as np

        # The transformer uses 14-pixel patches. Bound the long edge for panoramic inputs.
        scale = min(518 / min(frame.size), 924 / max(frame.size))
        size = tuple(max(14, round(edge * scale / 14) * 14) for edge in frame.size)
        pixels = np.asarray(frame.resize(size, Image.Resampling.BICUBIC), dtype=np.float32) / 255
        pixels = (pixels - np.float32([.485, .456, .406])) / np.float32([.229, .224, .225])
        tensor = np.ascontiguousarray(pixels.transpose(2, 0, 1)[None])
        prediction = self.session.run(['predicted_depth'], {'pixel_values': tensor})[0][0]
        low, high = np.percentile(prediction, [.5, 99.5])
        # Inverse depth compresses the far end of a room; keep those planes legible.
        relative = np.clip((prediction - low) / max(float(high - low), 1e-6), 0, 1)
        depth = np.uint8(np.sqrt(relative) * 255)
        smooth = cv2.medianBlur(depth, 5)
        return Image.fromarray(smooth).resize(frame.size, Image.Resampling.BILINEAR)


def jpeg(image):
    output = BytesIO()
    image.save(output, 'JPEG', quality=95)
    return output.getvalue()

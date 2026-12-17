"""YuNet face and mouth landmarks in coordinates relative to the video frame."""
from pathlib import Path


def face_detector():
    from cv2 import FaceDetectorYN

    weights = Path(__file__).with_name('face_detection_yunet_2023mar.onnx')
    return FaceDetectorYN.create(str(weights), '', (320, 320), .74, .3, 50)


def detect_faces(detector, image, minimum_fraction=.035):
    import cv2
    import numpy as np

    width, height = image.size
    detector.setInputSize((width, height))
    _, faces = detector.detect(cv2.cvtColor(np.asarray(image.convert('RGB')), cv2.COLOR_RGB2BGR))
    if faces is None:
        return []

    def rect(x1, y1, x2, y2):
        return [max(0, min(1, float(v / d))) for v, d in zip((x1, y1, x2, y2), (width, height, width, height))]

    candidates = []
    for face in sorted(faces, key=lambda result: result[2] * result[3], reverse=True)[:8]:
        x, y, w, h = face[:4]
        if w < width * minimum_fraction or h < height * minimum_fraction:
            continue
        nx, ny = face[8:10]
        mx1, my1, mx2, my2 = face[10:14]
        box = rect(x, y, x + w, y + h)
        mouth = rect(min(mx1, mx2) - .16 * w, min(my1, my2) - .13 * h,
                     max(mx1, mx2) + .16 * w, max(my1, my2) + .16 * h)
        point = [(box[0] + box[2] + 2 * float(nx / width)) / 4,
                 (box[1] + box[3] + 2 * float(ny / height)) / 4]
        candidates.append(dict(box=box, point=point, mouth=mouth))
    return candidates

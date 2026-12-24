"""Makes the close-up's pictures small enough for a phone (closeup.py). Runs once in the face
runtime's own Python, which has a picture library; the engine's has none. Processor only.

In and out: u32 length + jpeg for each picture. Argument: the new size as a share of the old.
"""

from __future__ import annotations

import io
import struct
import sys

QUALITY = 78


def main(share: float) -> int:
    data, out = sys.stdin.buffer.read(), sys.stdout.buffer
    try:
        from PIL import Image

        def shrink(jpeg: bytes) -> bytes:
            picture = Image.open(io.BytesIO(jpeg)).convert("RGB")
            small = io.BytesIO()
            picture.resize((round(picture.width * share), round(picture.height * share)), Image.Resampling.LANCZOS).save(small, "JPEG", quality=QUALITY)
            return small.getvalue()
    except ImportError:
        import cv2
        import numpy as np

        def shrink(jpeg: bytes) -> bytes:
            picture = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            small = cv2.resize(picture, None, fx=share, fy=share, interpolation=cv2.INTER_AREA)
            return cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, QUALITY])[1].tobytes()

    at = 0
    while at < len(data):
        length = struct.unpack_from("<I", data, at)[0]
        small = shrink(data[at + 4:at + 4 + length])
        out.write(struct.pack("<I", len(small)) + small)
        at += 4 + length
    return 0


if __name__ == "__main__":
    sys.exit(main(float(sys.argv[1])))

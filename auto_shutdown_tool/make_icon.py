import math
import struct
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent / "assets"
OUT_FILE = OUT_DIR / "shutdown_clock.ico"


def bgra(color: tuple[int, int, int, int]) -> bytes:
    r, g, b, a = color
    return bytes((b, g, r, a))


def make_dib(size: int) -> bytes:
    blue = (17, 103, 177, 255)
    white = (255, 255, 255, 255)
    transparent = (0, 0, 0, 0)
    pixels: list[bytes] = []
    center = (size - 1) / 2
    outer_radius = size * 0.47
    face_radius = size * 0.34
    ring_radius = size * 0.42

    for y in range(size - 1, -1, -1):
        for x in range(size):
            dx = x - center
            dy = y - center
            distance = math.hypot(dx, dy)
            color = transparent

            if distance <= outer_radius:
                color = blue
            if distance <= face_radius:
                color = white
            if face_radius < distance <= ring_radius:
                color = blue

            hour_hand = abs(x - center) <= size * 0.035 and center - size * 0.23 <= y <= center
            minute_hand = abs((y - center) - 0.35 * (x - center)) <= size * 0.04
            minute_bounds = center <= x <= center + size * 0.22 and center <= y <= center + size * 0.12
            hub = distance <= size * 0.055
            if (hour_hand or (minute_hand and minute_bounds) or hub) and distance <= face_radius:
                color = blue

            pixels.append(bgra(color))

    xor_bitmap = b"".join(pixels)
    mask_row_bytes = ((size + 31) // 32) * 4
    and_mask = b"\x00" * mask_row_bytes * size
    header = struct.pack(
        "<IIIHHIIIIII",
        40,
        size,
        size * 2,
        1,
        32,
        0,
        len(xor_bitmap) + len(and_mask),
        0,
        0,
        0,
        0,
    )
    return header + xor_bitmap + and_mask


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    sizes = [16, 24, 32, 48, 64, 128, 256]
    images = [make_dib(size) for size in sizes]

    header = struct.pack("<HHH", 0, 1, len(images))
    directory = bytearray()
    offset = 6 + len(images) * 16

    for size, image in zip(sizes, images, strict=True):
        width = 0 if size == 256 else size
        height = 0 if size == 256 else size
        directory.extend(
            struct.pack("<BBBBHHII", width, height, 0, 0, 1, 32, len(image), offset)
        )
        offset += len(image)

    with OUT_FILE.open("wb") as f:
        f.write(header)
        f.write(directory)
        for image in images:
            f.write(image)

    print(f"created {OUT_FILE}")


if __name__ == "__main__":
    main()

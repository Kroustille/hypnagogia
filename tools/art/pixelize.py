# Turns a generated picture into a game sprite: background and colour fringe removed, cropped, colours reduced on the
# full-size picture, then downscaled by majority vote per target pixel (no colour averaging, crisp outlines).
# Run with: uv run --with pillow python tools/art/pixelize.py IN OUT --size 16x24 [--colors 10] [--preview 10]
import argparse
from collections import Counter, deque

from PIL import Image


DARK_SHARE = 0.2


def pick_color(votes: Counter, dark_share: float) -> tuple:
    """Most frequent colour of a cell, except that a dark colour (outline, eyes) covering at least `dark_share`
    of the cell wins: thin dark lines would otherwise vanish when they straddle two cells."""
    total = sum(votes.values())
    winner = votes.most_common(1)[0][0]
    dark = [(color, count) for color, count in votes.items()
            if len(color) < 4 or color[3] > 0]
    dark = [(c, n) for c, n in dark if (c[0] + c[1] + c[2]) < 3 * 110 and n / total >= dark_share]
    if dark:
        return min(dark, key=lambda item: item[0][0] + item[0][1] + item[0][2])[0]
    return winner


def _distance(a: tuple, b: tuple) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1]) + abs(a[2] - b[2])


def remove_background(image: Image.Image, tolerance: int) -> tuple[Image.Image, tuple]:
    """Flood-fills from the four corners: every pixel close to the corner colour becomes transparent."""
    rgba = image.convert("RGBA")
    width, height = rgba.size
    pixels = rgba.load()
    background = pixels[0, 0][:3]
    seen = bytearray(width * height)
    queue = deque([(0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)])
    while queue:
        x, y = queue.popleft()
        if not (0 <= x < width and 0 <= y < height) or seen[y * width + x]:
            continue
        seen[y * width + x] = 1
        if _distance(pixels[x, y][:3], background) > tolerance:
            continue
        pixels[x, y] = (0, 0, 0, 0)
        queue.extend(((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)))
    return rgba, background


def despill(image: Image.Image, background: tuple, passes: int) -> Image.Image:
    """Removes the anti-aliased fringe: opaque pixels touching transparency and leaning towards the background hue."""
    width, height = image.size
    pixels = image.load()
    for _ in range(passes):
        to_clear = []
        for y in range(height):
            for x in range(width):
                r, g, b, a = pixels[x, y]
                if a == 0:
                    continue
                touches = any(0 <= x + dx < width and 0 <= y + dy < height and pixels[x + dx, y + dy][3] == 0
                              for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
                if touches and _leans_to((r, g, b), background):
                    to_clear.append((x, y))
        for x, y in to_clear:
            pixels[x, y] = (0, 0, 0, 0)
    return image


def _leans_to(color: tuple, background: tuple) -> bool:
    """True when the dominant channel of the background is clearly dominant in this colour too."""
    dominant = max(range(3), key=lambda i: background[i])
    others = [color[i] for i in range(3) if i != dominant]
    return color[dominant] > max(others) + 30


def reduce_colors(image: Image.Image, colors: int) -> Image.Image:
    """Palette of `colors` colours computed on the opaque pixels only; transparency kept as is."""
    alpha = image.getchannel("A")
    opaque = Image.new("RGB", image.size, (0, 0, 0))
    opaque.paste(image.convert("RGB"), mask=alpha)
    reduced = opaque.quantize(colors=colors, method=Image.Quantize.MEDIANCUT).convert("RGBA")
    reduced.putalpha(alpha.point(lambda a: 255 if a >= 128 else 0))
    return reduced


def majority_downscale(image: Image.Image, width: int, height: int, coverage: float) -> Image.Image:
    """Crops to the visible pixels, then each target pixel takes the most frequent opaque colour of its block.
    A block becomes transparent when fewer than `coverage` of its pixels are opaque. Ratio kept, bottom-centred."""
    box = image.getbbox()
    if box is not None:
        image = image.crop(box)
    scale = min(width / image.width, height / image.height)
    out_w, out_h = max(1, round(image.width * scale)), max(1, round(image.height * scale))
    pixels = image.load()
    sprite = Image.new("RGBA", (out_w, out_h), (0, 0, 0, 0))
    out = sprite.load()
    for ty in range(out_h):
        y0, y1 = int(ty * image.height / out_h), max(int(ty * image.height / out_h) + 1, int((ty + 1) * image.height / out_h))
        for tx in range(out_w):
            x0, x1 = int(tx * image.width / out_w), max(int(tx * image.width / out_w) + 1, int((tx + 1) * image.width / out_w))
            votes = Counter()
            total = 0
            for y in range(y0, y1):
                for x in range(x0, x1):
                    total += 1
                    pixel = pixels[x, y]
                    if pixel[3] > 0:
                        votes[pixel[:3]] += 1
            opaque = sum(votes.values())
            if total and opaque / total >= coverage:
                out[tx, ty] = (*votes.most_common(1)[0][0], 255)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    canvas.paste(sprite, ((width - out_w) // 2, height - out_h))
    return canvas


def _transitions(image: Image.Image, axis: int) -> list[int]:
    """Positions where the colour changes along the axis (0: columns, 1: rows), from every line of the image."""
    width, height = image.size
    pixels = image.load()
    found = []
    outer, inner = (height, width) if axis == 0 else (width, height)
    for o in range(outer):
        previous = None
        for i in range(inner):
            pixel = pixels[i, o] if axis == 0 else pixels[o, i]
            if previous is not None and pixel != previous:
                found.append(i)
            previous = pixel
    return found


def detect_grid(image: Image.Image, axis: int, smallest: int = 6) -> tuple[int, int] | None:
    """Pixel art drawn on a coarse grid: (cell size, offset) along the axis, or None when no grid stands out.
    Generated pictures are noisy inside each cell, so the score is the lift over chance: the share of colour
    transitions falling on the grid lines (±1 px) divided by the share a random grid of that size would get."""
    positions = _transitions(image, axis)
    if len(positions) < 20:
        return None
    length = image.size[axis]
    scored: list[tuple[int, float, int]] = []
    for size in range(smallest, min(96, length // 4) + 1):
        counts = Counter(p % size for p in positions)
        offset = max(range(size), key=lambda o: counts[o] + counts[(o - 1) % size] + counts[(o + 1) % size])
        hits = counts[offset] + counts[(offset - 1) % size] + counts[(offset + 1) % size]
        scored.append((size, (hits / len(positions)) / (3.0 / size), offset))
    if not scored:
        return None
    top = max(lift for _, lift, _ in scored)
    if top < 2.0:
        return None
    # Multiples of the true cell size score about as high as the cell itself: keep the smallest near the top.
    for size, lift, offset in scored:
        if lift >= 0.85 * top:
            return size, offset
    return None


def grid_sample(image: Image.Image) -> Image.Image | None:
    """Reads one colour per grid cell (majority of the cell's centre area): the native sprite, or None without a grid."""
    gx = detect_grid(image, 0)
    gy = detect_grid(image, 1)
    if gx is None or gy is None:
        return None
    (sx, ox), (sy, oy) = gx, gy
    box = image.getbbox()
    if box is None:
        return None
    first_x = ox + ((box[0] - ox) // sx) * sx
    first_y = oy + ((box[1] - oy) // sy) * sy
    cols = (box[2] - first_x + sx - 1) // sx
    rows = (box[3] - first_y + sy - 1) // sy
    pixels = image.load()
    native = Image.new("RGBA", (cols, rows), (0, 0, 0, 0))
    out = native.load()
    for r in range(rows):
        for c in range(cols):
            votes = Counter()
            cx, cy = first_x + c * sx, first_y + r * sy
            for y in range(cy, cy + sy):
                for x in range(cx, cx + sx):
                    if 0 <= x < image.width and 0 <= y < image.height:
                        votes[pixels[x, y]] += 1
            if votes:
                color = pick_color(votes, DARK_SHARE)
                out[c, r] = color if color[3] > 0 else (0, 0, 0, 0)
    print(f"grid {sx}x{sy} px, native sprite {cols}x{rows}")
    return native


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("target")
    parser.add_argument("--size", default="16x24", help="WIDTHxHEIGHT of the sprite")
    parser.add_argument("--colors", type=int, default=10)
    parser.add_argument("--tolerance", type=int, default=90, help="background match, sum of RGB differences")
    parser.add_argument("--despill", type=int, default=2, help="passes removing the background-tinted fringe")
    parser.add_argument("--coverage", type=float, default=0.4, help="opaque share for a target pixel to be drawn")
    parser.add_argument("--preview", type=int, default=0, help="also write TARGET-xN.png, scaled N times")
    parser.add_argument("--no-grid", dest="grid", action="store_false",
                        help="skip the coarse-grid detection and always downscale by majority vote")
    args = parser.parse_args()
    width, height = (int(v) for v in args.size.lower().split("x"))
    image, background = remove_background(Image.open(args.source), args.tolerance)
    image = reduce_colors(despill(image, background, args.despill), args.colors)
    native = grid_sample(image) if args.grid else None
    if native is not None and native.getbbox() is not None:
        native = native.crop(native.getbbox())
    if native is not None and native.width <= width and native.height <= height:
        sprite = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        sprite.paste(native, ((width - native.width) // 2, height - native.height))
    else:
        if native is not None:
            print(f"native sprite {native.width}x{native.height} is larger than {width}x{height}: majority downscale")
        sprite = majority_downscale(image, width, height, args.coverage)
    sprite.save(args.target)
    if args.preview > 1:
        sprite.resize((width * args.preview, height * args.preview), Image.Resampling.NEAREST).save(
            args.target.removesuffix(".png") + f"-x{args.preview}.png")
    print(f"saved {args.target} ({width}x{height}, {args.colors} colours)")


if __name__ == "__main__":
    main()

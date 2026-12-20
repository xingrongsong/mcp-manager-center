from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "assets" / "app.ico"


def build_icon() -> Image.Image:
    scale = 1024
    image = Image.new("RGBA", (scale, scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((58, 58, 966, 966), radius=224, fill=(255, 107, 44, 255))
    draw.rounded_rectangle((88, 88, 936, 936), radius=196, outline=(255, 137, 84, 255), width=12)
    points = [(286, 704), (286, 336), (512, 574), (738, 336), (738, 704)]
    draw.line(points, fill=(255, 255, 255, 255), width=86, joint="curve")
    for x, y in (points[0], points[2], points[4]):
        draw.ellipse((x - 43, y - 43, x + 43, y + 43), fill=(255, 255, 255, 255))
    return image


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    image = build_icon()
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    frames = [image.resize(size, Image.Resampling.LANCZOS) for size in sizes]
    frames[0].save(OUTPUT, format="ICO", sizes=sizes, append_images=frames[1:])
    print(OUTPUT)


if __name__ == "__main__":
    main()

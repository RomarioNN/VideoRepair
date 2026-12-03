from pathlib import Path
from PIL import Image, ImageDraw

out_path = Path(__file__).resolve().parent / "app.ico"
img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
draw = ImageDraw.Draw(img)

# Закруглённый фон в стиле Windows 11
draw.rounded_rectangle([16, 16, 240, 240], radius=48, fill=(0, 103, 192, 255))
# Значок кадра плёнки / воспроизведения
draw.rounded_rectangle([48, 64, 208, 192], radius=16, outline=(255, 255, 255, 240), width=10)
draw.polygon([(110, 96), (110, 160), (164, 128)], fill=(255, 255, 255, 245))

img.save(out_path, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (32, 32), (16, 16)])
print(f"Icon saved: {out_path}")

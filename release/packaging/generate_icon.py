"""Generate multi-resolution Windows .ico asset for DADUS AI."""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ICON_TARGETS = [
    Path(r"C:\Dadus AI Agent\release\packaging\dadus_ai.ico"),
    Path(r"C:\Dadus AI Agent\app\ui\static\assets\dadus_ai.ico"),
]

S = 512
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# Rounded obsidian badge background
d.rounded_rectangle((24, 24, S - 24, S - 24), radius=104, fill=(4, 10, 24, 255), outline=(0, 240, 255, 220), width=12)

# Subtle glowing ring
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
gd = ImageDraw.Draw(glow)
gd.ellipse((86, 86, S - 86, S - 86), outline=(56, 189, 248, 170), width=18)
glow = glow.filter(ImageFilter.GaussianBlur(14))
img = Image.alpha_composite(img, glow)

d = ImageDraw.Draw(img)
d.ellipse((96, 96, S - 96, S - 96), outline=(0, 240, 255, 190), width=6)

font = ImageFont.truetype(r"C:\Windows\Fonts\segoeuib.ttf", 250)
bbox = d.textbbox((0, 0), "D", font=font)
tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
d.text(((S - tw) // 2 - bbox[0], (S - th) // 2 - bbox[1] - 4), "D", font=font, fill=(0, 240, 255, 255))

sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
for tgt in ICON_TARGETS:
    tgt.parent.mkdir(parents=True, exist_ok=True)
    img.save(tgt, format="ICO", sizes=sizes)
    print(f"Saved ICO: {tgt} ({tgt.stat().st_size} bytes)")

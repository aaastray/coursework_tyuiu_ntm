import os
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont
from reportlab.pdfgen import canvas

folder = Path("examples")
folder.mkdir(exist_ok=True)
font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts/times.ttf"), 42)
image = Image.new("RGB", (1150, 450), "white")
ImageDraw.Draw(image).multiline_text(
    (60, 75), "СЛУЖЕБНАЯ ЗАПИСКА\nОтдел документационного обеспечения\nКопию приказа направить до 12 декабря.",
    font=font, fill="black", spacing=18,
)
image.save(folder / "memo.png")
doc = canvas.Canvas(str(folder / "mixed.pdf"))
doc.drawString(72, 740, "Digital text page for integration testing")
doc.showPage()
doc.drawImage(str(folder / "memo.png"), 30, 530, width=535, height=210)
doc.save()

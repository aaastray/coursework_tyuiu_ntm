import os
import unicodedata
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps
from tesserocr import PyTessBaseAPI, OEM, PSM

SAMPLES = [
    "СЛУЖЕБНАЯ ЗАПИСКА\nОтдел документационного обеспечения\n"
    "Просим направить копию приказа до 12 декабря 2026 года.",
    "СЧЁТ НА ОПЛАТУ\nСчёт № 418 от 07.12.2026\n"
    "Сумма к оплате составляет 15 780 рублей 50 копеек.",
    "АКТ ПРИЁМА-ПЕРЕДАЧИ\nКомиссия приняла 24 архивные папки.\n"
    "Приложение содержит перечень переданных документов.",
]

def normalize(text):
    return " ".join(unicodedata.normalize("NFC", text).split())

def distance(reference, prediction):
    row = list(range(len(prediction) + 1))
    for i, a in enumerate(reference, 1):
        next_row = [i]
        for j, b in enumerate(prediction, 1):
            next_row.append(min(row[j] + 1, next_row[-1] + 1,
                                row[j - 1] + (a != b)))
        row = next_row
    return row[-1]

def run(data_dir, font_path):
    font = ImageFont.truetype(font_path, 34)
    assert distance("акт", "арт") == 1
    assert normalize("  акт\nсчёт ") == "акт счёт"
    results = []
    with PyTessBaseAPI(path=str(data_dir), lang="rus",
                       oem=OEM.LSTM_ONLY, psm=PSM.SINGLE_BLOCK) as api:
        for i, sample in enumerate(SAMPLES, 1):
            clean = Image.new("L", (1200, 250), 255)
            ImageDraw.Draw(clean).multiline_text(
                (40, 35), sample, font=font, fill=0, spacing=15)
            reduced = clean.resize((345, 72), Image.Resampling.BICUBIC)
            faint = reduced.point(lambda x: round(150 + 0.30 * x))
            for kind, source in [("clean", clean), ("faint", faint)]:
                adjusted = ImageOps.autocontrast(source.resize(
                    (source.width * 3, source.height * 3),
                    Image.Resampling.BICUBIC))
                actual = []
                for image in (source, adjusted):
                    api.SetImage(image)
                    api.SetSourceResolution(300)
                    actual.append(normalize(api.GetUTF8Text()))
                    api.Clear()
                ref = normalize(sample)
                results.append((i, kind, len(ref), len(ref.split()),
                    [(distance(ref, pred),
                      distance(ref.split(), pred.split())) for pred in actual]))
    return results

if __name__ == "__main__":
    font = Path(os.environ["WINDIR"]) / "Fonts/times.ttf"
    for row in run(Path(os.environ["TESSDATA_PATH"]), font):
        print(row)

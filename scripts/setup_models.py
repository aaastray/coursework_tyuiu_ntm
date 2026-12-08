from pathlib import Path
from urllib.request import urlretrieve

def main():
    directory = Path("tessdata")
    directory.mkdir(exist_ok=True)
    for name in ("rus", "eng"):
        target = directory / f"{name}.traineddata"
        if target.is_file() and target.stat().st_size:
            continue
        temporary = target.with_suffix(".tmp")
        urlretrieve(f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/{target.name}", temporary)
        temporary.replace(target)
        print(target)


if __name__ == "__main__":
    main()

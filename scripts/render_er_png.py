"""Render ER schema v3 to SVG and PNG using the existing Pillow dependency."""
from html import escape
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).parents[1] / "docs" / "diagrams"
WIDTH, HEIGHT = 1600, 1250
BLUE, INK, BACKGROUND = "#23638a", "#172b43", "#f5f8fc"
REGULAR = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 17)
BOLD = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 21)
TITLE = ImageFont.truetype("C:/Windows/Fonts/arialbd.ttf", 30)

ENTITIES = {
    "documents": (50, 115, 440, ["id TEXT — PK", "name TEXT", "next_version_no INTEGER CHECK >= 1", "created_at TEXT"]),
    "document_versions": (570, 105, 470, ["id TEXT — PK", "document_id TEXT — FK → documents.id", "version_no INTEGER", "job_id TEXT — UNIQUE FK → jobs.id", "created_at TEXT", "UNIQUE(document_id, version_no)"]),
    "jobs": (1110, 95, 440, ["id TEXT — PK", "version_id TEXT, language TEXT, status TEXT", "page_count INTEGER, error_code TEXT", "source_path TEXT, original_filename TEXT", "file_hash TEXT, file_size INTEGER", "attempt_count INTEGER, worker_token TEXT", "started_at TEXT, finished_at TEXT", "created_at TEXT, updated_at TEXT", "heartbeat_at TEXT"]),
    "pages": (50, 570, 440, ["job_id TEXT — PK, FK → jobs.id", "page_no INTEGER — составной PK", "method TEXT, text TEXT"]),
    "revisions": (570, 570, 470, ["id TEXT — PK", "job_id TEXT — FK → jobs.id", "pages_json TEXT, created_at TEXT"]),
    "job_events": (1110, 570, 440, ["id INTEGER — PK", "job_id TEXT — FK → jobs.id", "event_type, old_status, new_status, level", "message, details_json, created_at — TEXT"]),
    "page_fts (FTS5)": (570, 900, 470, ["job_id, page_no, source, revision_id — UNINDEXED", "text — полнотекстовый индекс (unicode61)"]),
    "schema_version": (1110, 920, 440, ["version INTEGER"]),
}

# Edges are conceptual for page_fts (the FTS virtual table intentionally has no FK).
EDGES = [
    ([(490,200),(570,200)], "1 : 0..N", False, (505,177)),
    ([(1040,210),(1110,210)], "1 : 1", False, (1060,187)),
    ([(1110,365),(1040,500),(270,500),(270,570)], "1 : 0..N", False, (600,476)),
    ([(1110,405),(1080,530),(805,530),(805,570)], "1 : 0..N", False, (880,507)),
    ([(1330,436),(1330,570)], "1 : 0..N", False, (1340,535)),
    ([(270,737),(270,840),(700,840),(700,900)], "индексация", True, (480,818)),
    ([(805,737),(805,900)], "индексация", True, (815,818)),
]


def render_png():
    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    draw = ImageDraw.Draw(image)
    draw.text((WIDTH / 2, 35), "ER-модель SQLite OCR-сервиса (схема v3)", anchor="mt", font=TITLE, fill=INK)
    for points, label, dashed, label_position in EDGES:
        if dashed:
            for (ax, ay), (bx, by) in zip(points, points[1:]):
                steps = max(abs(bx - ax), abs(by - ay)) // 16 + 1
                for step in range(0, steps, 2):
                    p1 = step / steps
                    p2 = min(step + 1, steps) / steps
                    draw.line((ax + (bx-ax)*p1, ay + (by-ay)*p1,
                               ax + (bx-ax)*p2, ay + (by-ay)*p2), fill="#6d8da5", width=3)
        else:
            draw.line(points, fill="#6d8da5", width=3)
        draw.text(label_position, label, font=REGULAR, fill="#38546d")
    for name, (x, y, width, fields) in ENTITIES.items():
        height = 62 + len(fields) * 29 + 18
        draw.rounded_rectangle((x, y, x+width, y+height), radius=12, fill="white", outline=BLUE, width=3)
        draw.rounded_rectangle((x+2, y+2, x+width-2, y+54), radius=10, fill=BLUE)
        draw.rectangle((x+2, y+34, x+width-2, y+54), fill=BLUE)
        draw.text((x+width/2, y+13), name, anchor="mt", font=BOLD, fill="white")
        for index, field in enumerate(fields):
            draw.text((x+18, y+68+index*29), field, font=REGULAR, fill=INK)
    draw.text((50, 1205), "Нумерация хранится в documents.next_version_no; удалённые номера не используются снова.",
              font=REGULAR, fill="#38546d")
    image.save(OUT / "er-diagram.png", optimize=True)


def render_svg():
    chunks = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{HEIGHT}" viewBox="0 0 {WIDTH} {HEIGHT}">',
              f'<rect width="100%" height="100%" fill="{BACKGROUND}"/>',
              '<style>text{font-family:Arial,sans-serif;fill:#172b43}.title{font-size:30px;font-weight:bold}.head{font-size:21px;font-weight:bold;fill:white}.field{font-size:17px}.edge{stroke:#6d8da5;stroke-width:3;fill:none}.label{font-size:15px;fill:#38546d}</style>',
              '<text x="800" y="55" text-anchor="middle" class="title">ER-модель SQLite OCR-сервиса (схема v3)</text>']
    for points,label,dashed,label_position in EDGES:
        x1,y1=points[0]; x2,y2=points[-1]
        path_data="M"+" L".join(f"{x} {y}" for x,y in points)
        dash = ' stroke-dasharray="7 6"' if dashed else ""
        chunks.append(f'<path d="{path_data}" class="edge"{dash}/>')
        chunks.append(f'<text x="{label_position[0]}" y="{label_position[1]}" class="label">{escape(label)}</text>')
    for name,(x,y,width,fields) in ENTITIES.items():
        height=62+len(fields)*29+18
        chunks.extend([f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="12" fill="white" stroke="{BLUE}" stroke-width="3"/>',
                       f'<path d="M{x+12} {y} H{x+width-12} Q{x+width} {y} {x+width} {y+12} V{y+54} H{x} V{y+12} Q{x} {y} {x+12} {y}" fill="{BLUE}"/>',
                       f'<text x="{x+width/2}" y="{y+35}" text-anchor="middle" class="head">{escape(name)}</text>'])
        for index,field in enumerate(fields):
            chunks.append(f'<text x="{x+18}" y="{y+88+index*29}" class="field">{escape(field)}</text>')
    chunks.append('<text x="50" y="1205" class="label">Нумерация хранится в documents.next_version_no; удалённые номера не используются снова.</text>')
    chunks.append('</svg>')
    (OUT / "er-diagram.svg").write_text("\n".join(chunks), encoding="utf-8")


if __name__ == "__main__":
    render_png()
    render_svg()
    print(OUT / "er-diagram.png")
    print(OUT / "er-diagram.svg")

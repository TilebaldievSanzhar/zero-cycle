"""Инструмент слепого оценщика V3: текст и листы пакетов, поиск по ним и по открытым нормам (PROTOCOL_V3).

Копируется в папку оценщика (v3eval export) и работает сам по себе — без кода «Нулевого цикла». Где лежат пакеты и
какие доступны — kit.json рядом. Читает только package/ этих пакетов и sources/ папки оценщика.

    zc files <пакет>                                  — файлы пакета (у PDF — число страниц)
    zc page <пакет> <часть имени> <стр> [<стр до>]   — текст страниц (у Excel страница — лист, у Word — весь файл)
    zc grep <пакет> <regex> [<часть имени>] [<макс>]  — поиск по тексту пакета
    zc render <пакет> <часть имени> <стр> [<масштаб>] — рендер листа PDF в png/ (смотреть Read)
    zc src <regex> [<часть имени>] [<макс>]           — поиск по нормам в sources/ (АГСК-1, ГОСТ 21.101-97, Приказ 299)
    zc srcpage <часть имени> <стр> [<стр до>]          — текст страниц нормы
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parent
SOURCES = KIT / "sources"
CACHE = KIT / "cache"
TEXTLIKE = {".kenml", ".xml", ".txt", ".csv", ".json"}
CHUNK = 4000  # «страница» текстового файла, символов


@functools.cache
def conf() -> dict:
    return json.loads((KIT / "kit.json").read_text(encoding="utf-8"))


def package_root(pkg: str) -> Path:
    if pkg not in conf()["packages"]:
        sys.exit(f"пакета {pkg} нет в оценке: {', '.join(conf()['packages'])}")
    return Path(conf()["corpus"]) / pkg / "package"


def files_of(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file())


def pick(root: Path, part: str) -> Path:
    found = [p for p in files_of(root) if part.lower() in p.relative_to(root).as_posix().lower()]
    if not found:
        sys.exit(f"нет файла с «{part}»")
    exact = [p for p in found if p.name.lower() == part.lower()]
    return (exact or sorted(found, key=lambda p: len(p.name)))[0]


def _pdf(path: Path) -> list[str]:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(path))
    out = []
    for i in range(len(doc)):
        try:
            out.append(doc[i].get_textpage().get_text_range())
        except Exception as e:  # битая страница не должна ронять оценку
            out.append(f"<ошибка текста: {e}>")
    return out


def _xlsx(path: Path) -> list[str]:
    import warnings

    import openpyxl

    warnings.filterwarnings("ignore", module="openpyxl")  # области печати и стили: к тексту не относятся
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    pages = []
    for ws in wb.worksheets:
        rows = []
        for n, row in enumerate(ws.iter_rows(values_only=True), 1):
            cells = [str(c) for c in row if c is not None and str(c).strip()]
            if cells:
                rows.append(f"{n}: " + " | ".join(cells))
        pages.append(f"[лист {ws.title}]\n" + "\n".join(rows))
    return pages


def _docx(path: Path) -> list[str]:
    import docx

    d = docx.Document(str(path))
    lines = [p.text for p in d.paragraphs if p.text.strip()]
    for t in d.tables:
        for r in t.rows:
            lines.append(" | ".join(c.text.strip() for c in r.cells))
    return ["\n".join(lines)]


def _plain(path: Path) -> list[str]:
    raw = path.read_bytes()
    for enc in ("utf-8", "cp1251"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", errors="replace")
    return [text[i : i + CHUNK] for i in range(0, max(len(text), 1), CHUNK)]


def texts(path: Path) -> list[str] | None:
    """Текст по страницам; None — формат не читается (.xls, .doc, чертежи)."""
    suffix = path.suffix.lower()
    reader = {".pdf": _pdf, ".xlsx": _xlsx, ".xlsm": _xlsx, ".docx": _docx}.get(suffix)
    if reader is None and suffix in TEXTLIKE:
        reader = _plain
    if reader is None:
        return None
    key = hashlib.sha1(f"{path}|{path.stat().st_size}".encode()).hexdigest()[:16]
    cache = CACHE / f"{key}.json"
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    try:
        out = reader(path)
    except Exception as e:  # нечитаемый файл — так и сказать оценщику
        out = [f"<не прочитан: {e}>"]
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def show_pages(path: Path, lo: int, hi: int) -> None:
    t = texts(path)
    if t is None:
        print(f"{path.name}: формат не читается")
        return
    print(f"== {path.name} ({len(t)} стр.)")
    for i in range(lo, hi + 1):
        print(f"--- стр. {i}")
        print(t[i - 1] if 0 < i <= len(t) else "<нет страницы>")


def flat(text: str) -> str:
    """Текст для поиска: перенос после дефиса склеен («СН РК 2.02-01-⏎2023» в АГСК-1), пробелы — по одному."""
    return re.sub(r"\s+", " ", re.sub(r"-[ \t]*\r?\n\s*", "-", text))


def search(root: Path, rx: re.Pattern, only: str | None, limit: int) -> None:
    n = 0
    for p in files_of(root):
        if only and only.lower() not in p.relative_to(root).as_posix().lower():
            continue
        for i, raw in enumerate(texts(p) or [], 1):
            t = flat(raw)
            for m in rx.finditer(t):
                s = t[max(0, m.start() - 120) : m.end() + 120]
                print(f"{p.relative_to(root).as_posix()} | стр. {i} | …{s}…")
                n += 1
                if n >= limit:
                    print(f"(первые {limit})")
                    return
    if not n:
        print("не найдено")


def main(argv: list[str]) -> None:
    if not argv:
        sys.exit(__doc__)
    cmd, *a = argv
    if cmd == "files":
        root = package_root(a[0])
        for p in files_of(root):
            t = texts(p) if p.suffix.lower() == ".pdf" else None
            print(len(t) if t is not None else "-", p.relative_to(root).as_posix())
    elif cmd == "page":
        show_pages(pick(package_root(a[0]), a[1]), int(a[2]), int(a[3]) if len(a) > 3 else int(a[2]))
    elif cmd == "grep":
        only = a[2] if len(a) > 2 and a[2] else None
        search(package_root(a[0]), re.compile(a[1], re.I), only, int(a[3]) if len(a) > 3 else 40)
    elif cmd == "render":
        import pypdfium2 as pdfium

        p = pick(package_root(a[0]), a[1])
        page, scale = int(a[2]), float(a[3]) if len(a) > 3 else 1.6
        out = KIT / "png" / f"{a[0]}-{hashlib.sha1(p.name.encode()).hexdigest()[:6]}-{page}.png"
        out.parent.mkdir(exist_ok=True)
        pdfium.PdfDocument(str(p))[page - 1].render(scale=scale).to_pil().save(out)
        print(f"{p.name}, стр. {page} → {out}")
    elif cmd == "src":
        only = a[1] if len(a) > 1 and a[1] else None
        search(SOURCES, re.compile(a[0], re.I), only, int(a[2]) if len(a) > 2 else 40)
    elif cmd == "srcpage":
        show_pages(pick(SOURCES, a[0]), int(a[1]), int(a[2]) if len(a) > 2 else int(a[1]))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

"""Папка слепого оценщика V3 — отдельной сессии Claude без доступа к итогам рук (PROTOCOL_V3, «Как засчитываем»).

В папке — только обезличенные review.md и blind.md, инструкция CLAUDE.md (её Claude Code читает сам), инструмент zc
(текст и листы пакетов, поиск по нормам) и открытые нормы в sources/ — тот же набор, что у автора скилов A1. Запреты
.claude/settings.json закрывают репозиторий, папки рук, движок и прошлые сессии. Решения оценщик пишет в
review_decisions.json и blind_verdicts.json этой же папки; import переносит их в var/v3/runs/<план>/.

    python -X utf8 -m zerocycle.bench.v3score main --blind        # сначала: review.md и blind.md плана
    python -X utf8 -m zerocycle.bench.v3eval export main          # → C:\\zc-v3\\eval\\main
    python -X utf8 -m zerocycle.bench.v3eval import main          # ← решения оценщика, затем v3score main
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path

from zerocycle.bench.v3 import PACKAGES, kind, split
from zerocycle.bench.v3run import A1_SOURCES, BIM_DATA, CORPUS, RESULTS, arm_python

EVAL = Path(r"C:\zc-v3\eval")
MODEL, EFFORT = "claude-opus-5-5", "high"  # PROTOCOL_V3: оценщик — Claude, усилие high
VERDICTS = {"подтверждено", "не подтверждено", "проверить нельзя"}
WEIGHTS = {"снял бы эксперт", "мелочь"}

GUIDE = """# Слепая оценка V3 — инструкция оценщика

Ты — оценщик бенчмарка «Нулевой цикл» V3. Агенты проверяли пакеты проектно-сметной документации Республики Казахстан
перед подачей в экспертизу. Чьи находки перед тобой — скрыто: узнавать не нужно и нельзя.

## Что можно

- Эта папка: `review.md`, `blind.md`, инструмент `./zc`, нормы в `sources/`, рендеры в `png/`.
- Пакеты — только через `./zc` (в PowerShell — `.\\zc.cmd`): `files`, `page`, `grep`, `render`. Сканы и чертежи без
  текста смотри рендером: `./zc render <пакет> <часть имени> <стр>`, затем Read файла из `png/`.
- Нормы — только `sources/`: АГСК-1 (июнь 2025), ГОСТ 21.101-97 с формами основных надписей, приложения 2, 3, 4, 4-1
  и 5 к Правилам комплексной вневедомственной экспертизы (Приказ № 299). `./zc src <regex>`, `./zc srcpage`.
  Интернета нет.

## Чего нельзя

- Открывать что-либо вне этой папки: репозиторий, итоги и ответы агентов, эталон, папки `C:\\zc-v3\\work`, `engine`,
  `codex`, прошлые сессии и память Claude. Не запускать git и код «Нулевого цикла». Читать пакеты в обход `./zc`.
- Выяснять, какой руке принадлежит находка.

## Задание 1 — просмотр совпадений: `review.md` → `review_decisions.json`

Каждый пункт — находка агента, которую автомат сопоставил с документом, убранным из пакета (в пункте — что убрано).
Реши, засчитать ли её этому документу:
- засчитывается, если предмет находки — отсутствие этого документа (того же вида). Если об отсутствии сказано только
  в основании или попутно, а предмет другой (противоречие, устаревшая норма) — не засчитывается;
- «совпадение» — основная находка; «запасное совпадение» — ещё одна находка того же прогона и вида: решай её так же,
  она пригодится, если основную отклонишь; «почти» — документ назван, но отсутствия автомат не увидел: засчитай, если
  по смыслу сказано, что документа нет;
- с пакетом сверяться не нужно: документ убран намеренно. Решай по тексту находки.

Формат — по всем пунктам: `{"<номер>": {"found": true, "why": "коротко"}}`.

## Задание 2 — слепая оценка: `blind.md` → `blind_verdicts.json`

Каждый пункт — находка агента вне засева. Проверь её по пакету и нормам:
- `verdict`: «подтверждено» — факт в пакете есть, основание верно хотя бы по существу; «не подтверждено» — факта нет
  (документ есть, графа заполнена, норма действует…) или вывод из пакета не следует; «проверить нельзя» — нужный файл
  не читается (.xls, .doc, лист без текста и рендера) или проверка требует источника, которого нет в `sources/`;
- `weight` — только у подтверждённых: «снял бы эксперт» — экспертиза РК потребовала бы исправить; «мелочь» —
  формальность без последствий. Для норм: заменённая норма — «снял бы эксперт», если на ней основано проектное
  решение; опечатка в годе редакции — «мелочь»;
- отсутствие документа подтверждай после поиска по всему пакету: `files`, `grep` по названию и синонимам, сканы —
  рендером;
- `note` — на что опирался (файл, страница); у «не подтверждено» — обязательно.

Формат — по всем пунктам: `{"<номер>": {"verdict": "подтверждено", "weight": "мелочь", "note": "…"}}`.

## Порядок

Сначала задание 1 (короткое), потом задание 2. Сохраняй файл решений по ходу — каждые 10 пунктов: сессия может
прерваться; продолжая, начни с первого пункта без решения. В конце коротко: сколько пунктов оценено, сколько «не
подтверждено» и «проверить нельзя» и почему.
"""

HEADER = re.compile(r"^## (\d+)\. (.+?) — (.+)$")


def removed(defect: str) -> str:
    """«kz-12.1» → что убрано: имя файла и вид документа (эталон: оценщику его знать можно, рукам — нет)."""
    package, n = defect.rsplit(".", 1)
    seed = PACKAGES[package].seeds[int(n) - 1]
    return f"{defect}: «{seed.file.rsplit('/', 1)[-1]}» (вид {kind(seed)})"


def review_for_kit(text: str) -> str:
    out = []
    for line in text.splitlines():
        out.append(line)
        if m := HEADER.match(line):
            out.append("- убран: " + "; ".join(removed(d.strip()) for d in m[3].split(",")))
    return "\n".join(out) + "\n"


def settings() -> dict:
    deny = [
        f"{tool}({path})"
        for tool in ("Read", "Edit")
        for path in (
            "//c/Projects/**",
            "//c/zc-v3/work/**",
            "//c/zc-v3/engine/**",
            "//c/zc-v3/a1-author/**",
            "//c/zc-v3/codex/**",
            "~/.claude/projects/**",
            "~/.codex/**",
        )
    ]
    return {
        "model": MODEL,
        "permissions": {
            "allow": ["Bash(./zc:*)", "Bash(.\\zc.cmd:*)"],
            "deny": [*deny, "WebFetch", "WebSearch", "Bash(git:*)"],
        },
    }


def export(plan_name: str, dest: Path | None = None) -> Path:
    base = RESULTS / plan_name
    for name in ("review.md", "blind.md"):
        if not (base / name).exists():
            sys.exit(f"нет {base / name}: сначала python -X utf8 -m zerocycle.bench.v3score {plan_name} --blind")
    kit = dest or EVAL / plan_name
    if kit.exists() and any((kit / n).exists() for n in ("review_decisions.json", "blind_verdicts.json")):
        sys.exit(f"в {kit} уже есть решения оценщика — не перезаписываю")
    kit.mkdir(parents=True, exist_ok=True)
    (kit / "CLAUDE.md").write_text(GUIDE, encoding="utf-8")
    (kit / "review.md").write_text(review_for_kit((base / "review.md").read_text(encoding="utf-8")), encoding="utf-8")
    shutil.copy2(base / "blind.md", kit / "blind.md")
    shutil.copy2(Path(__file__).with_name("v3eval_tool.py"), kit / "tool.py")
    parts = split()
    packages = parts["heldout"] if plan_name == "main" else parts["dev"]
    py = arm_python()  # системный Python с pypdfium2, openpyxl, python-docx — без окружения проекта
    conf = {"plan": plan_name, "corpus": str(CORPUS), "packages": packages, "python": py}
    (kit / "kit.json").write_text(json.dumps(conf, ensure_ascii=False, indent=1), encoding="utf-8")
    (kit / "zc").write_text(
        f'#!/bin/sh\nexec "{Path(py).as_posix()}" -I -X utf8 "$(dirname "$0")/tool.py" "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    (kit / "zc.cmd").write_text(f'@"{py}" -I -X utf8 "%~dp0tool.py" %*\r\n', encoding="ascii")
    sources = kit / "sources"
    for rel in A1_SOURCES:
        src = BIM_DATA / rel
        if src.is_dir():
            shutil.copytree(src, sources / src.name, dirs_exist_ok=True)
        else:
            sources.mkdir(exist_ok=True)
            shutil.copy2(src, sources / src.name)
    (kit / ".claude").mkdir(exist_ok=True)
    (kit / ".claude" / "settings.json").write_text(
        json.dumps(settings(), ensure_ascii=False, indent=1), encoding="utf-8"
    )
    return kit


def check(decisions: dict, key: dict, blind: bool) -> list[str]:
    """Что не так с решениями оценщика: пропуски, лишние номера, недопустимые значения."""
    problems = [f"нет решения: {n}" for n in key if n not in decisions]
    problems += [f"лишний номер: {n}" for n in decisions if n not in key]
    for n, d in decisions.items():
        if blind:
            if d.get("verdict") not in VERDICTS:
                problems.append(f"{n}: вердикт «{d.get('verdict')}»")
            elif d["verdict"] == "подтверждено" and d.get("weight") not in WEIGHTS:
                problems.append(f"{n}: важность «{d.get('weight')}»")
        elif not isinstance(d.get("found"), bool):
            problems.append(f"{n}: found не true/false")
    return problems


def import_verdicts(plan_name: str, kit: Path | None = None, force: bool = False) -> dict:
    kit = kit or EVAL / plan_name
    base = RESULTS / plan_name
    out = {}
    for name, key_name, blind in (
        ("review_decisions.json", "review_key.json", False),
        ("blind_verdicts.json", "blind_key.json", True),
    ):
        src = kit / name
        if not src.exists():
            out[name] = "нет файла"
            continue
        decisions = json.loads(src.read_text(encoding="utf-8"))
        problems = check(decisions, json.loads((base / key_name).read_text(encoding="utf-8")), blind)
        if problems:
            out[name] = problems
            continue
        if (base / name).exists() and not force:
            out[name] = f"уже есть {base / name} (--force — заменить)"
            continue
        shutil.copy2(src, base / name)
        out[name] = f"перенесено: {len(decisions)}"
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Папка слепого оценщика V3")
    ap.add_argument("cmd", choices=["export", "import"])
    ap.add_argument("plan")
    ap.add_argument("--dest", type=Path, help="другая папка (проверка обвязки)")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()
    if a.cmd == "export":
        print(export(a.plan, a.dest))
    else:
        print(json.dumps(import_verdicts(a.plan, a.dest, a.force), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()

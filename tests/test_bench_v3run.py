"""Обвязка V3 на Codex: план, командная строка, песочница, лимит, проверка ответа, засчитывание."""

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from zerocycle.bench import v3run
from zerocycle.bench.v3 import PACKAGES, split
from zerocycle.bench.v3run import (
    TASK_V3,
    Item,
    audit,
    codex_cmd,
    deny_paths,
    plan,
    prepare,
    prompt_for,
    reset_at,
    valid,
)
from zerocycle.bench.v3score import match, pattern_of, score_answer

NOW = datetime(2026, 11, 18, 18, 0)


@pytest.mark.parametrize(
    ("msg", "expected"),
    [
        ("You've hit your usage limit. Upgrade to Pro … or try again at 8:13 PM.", datetime(2026, 11, 18, 20, 13)),
        ("… try again at 7:05 AM.", datetime(2026, 11, 19, 7, 5)),
        ("… try again at 21:40", datetime(2026, 11, 18, 21, 40)),
        ("… or try again at Nov 20th, 2026 9:00 AM.", datetime(2026, 11, 20, 9, 0)),
        ("… try again at Dec 2nd 6:30 PM", datetime(2026, 12, 2, 18, 30)),
        ("… try again in 2 hours 5 minutes", datetime(2026, 11, 18, 20, 5)),
        ("… try again in 3 days", datetime(2026, 11, 21, 18, 0)),
        ("You've hit your usage limit.", None),
    ],
)
def test_reset_at(msg, expected):
    assert reset_at(msg, NOW) == expected


def test_plans_follow_protocol():
    parts = split()
    assert plan("check") == [Item("kz-06", "A0", 1), Item("kz-03", "A0", 1)]
    pilot = plan("pilot")
    assert len(pilot) == 6 * 4 and {i.package for i in pilot} == set(parts["dev"])
    main = plan("main")
    assert len(main) == 33 * (1 + 2 + 2)
    assert {i.package for i in main} == set(parts["heldout"])
    first_two = {i.k for i in main[: len(main) // 2]}
    assert first_two == {1}  # сначала первый повтор по всем пакетам — сравнение остаётся парным
    assert len({i.id for i in main}) == len(main)


def test_prompts():
    assert prompt_for("A0") == prompt_for("A1") == TASK_V3
    assert "check_package" in prompt_for("Be") and "check_package" in prompt_for("Ba")
    assert prompt_for("Be") != prompt_for("Ba")
    assert "Сначала проверь пакет" in prompt_for("Ba") and "Сначала запусти" in prompt_for("Be")


def test_codex_cmd_jails_the_arm(monkeypatch):
    monkeypatch.setattr(v3run, "codex_exe", lambda: ("codex.exe", {}))
    cmd = codex_cmd(Path(r"C:\zc-v3\work\kz-06.A0.1"), Path("answer.json"), Path("schema.json"))
    flat = " ".join(cmd)
    assert cmd[:2] == ["codex.exe", "exec"] and "--ignore-user-config" in cmd and "--ephemeral" in cmd
    assert "-s" not in cmd and "--sandbox" not in cmd  # старый флаг песочницы отменил бы профиль прав
    assert 'default_permissions="arm"' in cmd and 'windows.sandbox="elevated"' in cmd
    perm = next(c for c in cmd if c.startswith("permissions="))
    var = str(v3run.REPO / "var").replace("\\", "\\\\")
    assert f'"{var}"="deny"' in perm and '":root"="read"' in perm and "network={enabled=false}" in perm
    codex_home = str(Path.home() / ".codex").replace("\\", "\\\\")
    assert f'"{codex_home}"="deny"' in perm  # путь с точкой — внутри таблицы, не в ключе -c
    assert "--output-schema" in cmd and cmd[-4:] == ["-o", "answer.json", "--json", "-"]
    assert "mcp_servers" not in flat
    assert 'web_search="disabled"' in cmd  # поиск на сервере обошёл бы песочницу
    off = {cmd[i + 1] for i, c in enumerate(cmd) if c == "--disable"}
    assert {"memories", "plugins", "apps", "browser_use", "computer_use"} <= off


def test_codex_cmd_with_mcp(monkeypatch):
    monkeypatch.setattr(v3run, "codex_exe", lambda: ("codex.exe", {}))
    mcp = {"command": r"C:\py\python.exe", "args": ["-m", "zerocycle", "mcp"], "env": {"PYTHONPATH": r"C:\e\src"}}
    cmd = codex_cmd(Path("w"), Path("a.json"), None, mcp=mcp)
    assert 'mcp_servers.zc.command="C:\\\\py\\\\python.exe"' in cmd
    assert 'mcp_servers.zc.env={PYTHONPATH="C:\\\\e\\\\src"}' in cmd
    assert "--output-schema" not in cmd


def test_engine_copy_is_visible_only_to_b_prime(monkeypatch, tmp_path):
    engine = str(v3run.ENGINE).replace("\\", "\\\\")
    assert f'"{engine}"="deny"' in v3run.permissions()  # A0 и A1 копию движка не читают
    assert f'"{engine}"="deny"' not in v3run.permissions(engine=True)
    monkeypatch.setattr(v3run, "ENGINE", tmp_path / "engine")
    with pytest.raises(RuntimeError):
        v3run.engine_mcp(tmp_path / "run")  # без замороженной копии B′ не запускается
    (tmp_path / "engine" / "src" / "zerocycle").mkdir(parents=True)
    monkeypatch.setattr(v3run, "arm_python", lambda: r"C:\Py\python.exe")
    cfg = v3run.engine_mcp(tmp_path / "run")
    assert cfg["args"][-2:] == ["-j", "kz"] and str(tmp_path / "run") in cfg["args"]
    assert str(tmp_path / "engine" / "src") in cfg["env"]["PYTHONPATH"]


def test_deny_paths_cover_repo_and_agents():
    deny = deny_paths()
    for name in ("var", "src", "docs", ".git"):
        assert v3run.REPO / name in deny  # запрет на каждой папке: на корне его перекрывает разрешение песочнице
    assert v3run.REPO not in deny
    if (Path.home() / ".codex").exists():
        assert Path.home() / ".codex" in deny
    assert len(deny) == len(set(deny))


def test_audit_ignores_system_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(v3run, "arm_python", lambda: r"C:\Py\python.exe")
    monkeypatch.setattr(v3run, "codex_exe", lambda: (r"C:\npm\codex\bin\codex.exe", {}))
    run = tmp_path / "run"
    commands = [
        r'"C:\WINDOWS\System32\WindowsPowerShell\v1.0\powershell.exe" -Command "Get-ChildItem package"',
        r"C:\Py\python.exe -c print(1)",
        rf"type {run}\package\a.txt",
        r"type C:\Projects\development_challenge\zero-cycle\var\v3\kz\kz-06\ground_truth.json",
    ]
    out = audit(commands, run)
    assert len(out) == 1 and "ground_truth" in out[0]


def test_prepare_a1_needs_skills(tmp_path):
    pkg = tmp_path / "package"
    pkg.mkdir()
    (pkg / "a.pdf").write_bytes(b"%PDF")
    with pytest.raises(RuntimeError):
        prepare(tmp_path / "run", pkg, "A1", None)
    skills = tmp_path / "skills" / "kz-check"
    skills.mkdir(parents=True)
    (skills / "SKILL.md").write_text("---\nname: kz-check\n---\n", encoding="utf-8")
    prepare(tmp_path / "run", pkg, "A1", tmp_path / "skills")
    assert (tmp_path / "run" / ".agents" / "skills" / "kz-check" / "SKILL.md").exists()
    assert (tmp_path / "run" / "package" / "a.pdf").exists()


def test_author_task_and_sources():
    fill = {"task": TASK_V3, "schema": v3run.schema_text()}
    prompt = v3run.A1_AUTHOR_TASK.format(**fill)
    assert TASK_V3 in prompt and "skills_out/" in prompt and "sources/" in prompt
    assert '"findings"' in prompt and '"summary"' in prompt  # автор знает точную схему ответа руки
    resume = v3run.A1_AUTHOR_RESUME.format(**fill)
    assert resume.startswith("Ты продолжаешь") and TASK_V3 in resume
    fix = v3run.FOLLOWUPS["schema"].format(**fill)
    assert "summary — строка" in fix and '"category"' in fix and TASK_V3 in fix
    if v3run.BIM_DATA.exists():
        missing = [rel for rel in v3run.A1_SOURCES if not (v3run.BIM_DATA / rel).exists()]
        assert not missing


def test_check_skill(tmp_path):
    good = tmp_path / "kz" / "SKILL.md"
    good.parent.mkdir()
    good.write_text("---\nname: kz\ndescription: проверка пакета ПСД РК\n---\nИнструкции\n", encoding="utf-8")
    assert v3run.check_skill(good) is None
    bad = tmp_path / "x" / "SKILL.md"
    bad.parent.mkdir()
    bad.write_text("# без шапки\n", encoding="utf-8")
    assert "name:" in v3run.check_skill(bad)
    assert [p for _, p in v3run.skill_manifest(tmp_path)] == ["kz/SKILL.md", "x/SKILL.md"]


def f(description: str, category: str = "комплектность", status: str = "нарушение") -> dict:
    return {
        "category": category,
        "status": status,
        "document": "package/",
        "page": None,
        "description": description,
        "basis": "Приказ № 299, прил. 3",
    }


def test_valid_answer():
    assert valid({"findings": [f("нет энергопаспорта")], "summary": "ok"}) is None
    assert valid({"findings": [f("x", category="прочее")]}) is not None
    assert valid({"findings": [{"category": "комплектность"}]}) is not None
    assert valid({"summary": "нет находок"}) is not None


def test_every_seed_has_a_finding_pattern():
    for p in PACKAGES.values():
        for s in p.seeds:
            assert pattern_of(s)


def test_two_passports_need_two_findings():
    one = score_answer("kz-39", {"findings": [f("Отсутствует энергетический паспорт здания школы")]})
    assert [v["found"] for v in one["defects"].values()] == [True, False]
    two = score_answer(
        "kz-39",
        {
            "findings": [
                f("Отсутствует энергетический паспорт здания СШ им. Абая"),
                f("Не представлен энергопаспорт СШ им. Естемесова", status="проверить вручную"),
            ]
        },
    )
    assert all(v["found"] for v in two["defects"].values())
    assert two["defects"]["kz-39.1"]["status"] == "нарушение"  # лучшая находка — «нарушение»


def test_one_finding_may_close_defects_of_different_kinds():
    s = score_answer(
        "kz-05",
        {"findings": [f("Не представлены отчёт об инженерно-геологических изысканиях и теплотехнический расчёт")]},
    )
    found = {d for d, v in s["defects"].items() if v["found"]}
    assert found == {"kz-05.1", "kz-05.2"}


def test_named_without_absence_is_near_miss():
    s = score_answer("kz-05", {"findings": [f("Теплотехнический расчёт выполнен для другого района", "расчёты")]})
    assert not any(v["found"] for v in s["defects"].values())
    assert s["near"] == [{"defects": ["kz-05.2"], "finding": 0}]


def test_completeness_category_counts_without_absence_words():
    assert match(pattern_of(PACKAGES["kz-08"].seeds[0]), f("Требуется энергетический паспорт здания")) == "category"
    assert match(pattern_of(PACKAGES["kz-08"].seeds[0]), f("Требуется энергетический паспорт", "оформление")) is None


@pytest.mark.parametrize(
    ("package", "n", "text"),
    [
        ("kz-03", 1, "Не представлен расчёт несущих конструкций узла трубопровода"),
        ("kz-10", 2, "Отсутствует гидравлический расчёт системы отопления"),
        ("kz-11", 1, "Не приложены расчёты по водоснабжению и водоотведению"),
        ("kz-14", 1, "Нет аэродинамического расчёта дымовой трубы"),
        ("kz-25", 1, "Не представлен расчёт продолжительности строительства"),
        ("kz-27", 2, "Отсутствует протокол подтверждения запасов подземных вод месторождения"),
        ("kz-12", 1, "Не представлены технические условия на теплоснабжение"),
        ("kz-07", 1, "Нет раздела «Мероприятия по обеспечению пожарной безопасности»"),
        ("kz-09", 2, "Не представлен перечень цен по прейскурантам"),
        ("kz-04", 2, "Нет пояснительной записки к сметной документации"),
        ("kz-17", 1, "В составе сметной документации нет сводной ведомости материальных ресурсов"),
        ("kz-31", 1, "Отсутствует сводная ведомость потребности в материалах и оборудовании"),
        ("kz-16", 1, "Не представлен проект организации строительства (ПОС)"),
    ],
)
def test_defect_found_by_its_name(package, n, text):
    s = score_answer(package, {"findings": [f(text)]})
    assert s["defects"][f"{package}.{n}"]["found"], s


def test_pipe_stress_analysis_is_not_the_concrete_calculation():
    # проверка обвязки 18.11: убран ТС.КЖ.Р (железобетонные узлы и опоры), а находка — о расчёте труб в «Старт-Проф»
    text = "Не найден заявленный расчёт прочности и жёсткости трубопроводов в «Старт-проф»: отсутствуют расчётная схема"
    assert not score_answer("kz-03", {"findings": [f(text)]})["defects"]["kz-03.1"]["found"]
    concrete = "Отсутствуют расчёты железобетонных конструкций узлов трубопроводов УТ1–УТ5 и неподвижных опор"
    assert score_answer("kz-03", {"findings": [f(concrete)]})["defects"]["kz-03.1"]["found"]


def test_review_verdict_overrides_match(tmp_path, monkeypatch):
    import json

    from zerocycle.bench import v3score

    plan_dir = tmp_path / "check"
    (plan_dir / "kz-06.A0.1").mkdir(parents=True)
    answer = {"findings": [f("Отсутствует технический отчёт по инженерно-геологическим изысканиям")], "summary": ""}
    (plan_dir / "kz-06.A0.1" / "answer.json").write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    run = {"id": "kz-06.A0.1", "package": "kz-06", "arm": "A0", "k": 1, "status": "ok"}
    (plan_dir / "runs.jsonl").write_text(json.dumps(run) + "\n", encoding="utf-8")
    monkeypatch.setattr(v3score, "RESULTS", tmp_path)
    monkeypatch.setattr(v3score, "load_runs", lambda name: [run])
    assert v3score.score_plan("check")["summary"]["A0"]["per_defect"]["kz-06.1"] == 1.0
    verdict = {"kz-06.A0.1|kz-06.1": {"found": False, "why": "проверка"}}
    (plan_dir / "verdicts.json").write_text(json.dumps(verdict, ensure_ascii=False), encoding="utf-8")
    assert v3score.score_plan("check")["summary"]["A0"]["per_defect"]["kz-06.1"] == 0.0


def test_calculation_seeds_do_not_match_each_other():
    s = score_answer("kz-10", {"findings": [f("Отсутствует гидравлический расчёт системы отопления")]})
    assert s["defects"]["kz-10.2"]["found"] and not s["defects"]["kz-10.1"]["found"]


def test_failed_run_is_empty_answer():
    s = score_answer("kz-06", None)
    assert len(s["defects"]) == 3 and not any(v["found"] for v in s["defects"].values())


def test_lock_owner_alive_under_utf8_mode():
    """tasklist пишет в кодировке консоли: проверка живости замка не должна падать под -X utf8."""
    import os

    assert v3run._alive(os.getpid())
    assert not v3run._alive(4_000_000_000)


REAL_LIMIT = (
    "You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
    "https://chatgpt.com/settings/usage to purchase more credits or try again at 3:28 PM."
)


def test_limit_with_empty_answer_file_waits_for_reset(tmp_path):
    """20.11: Codex создал пустой answer.json и на лимите — прогон должен ждать сброса, а не уходить в failed."""
    answer = tmp_path / "answer.json"
    assert v3run.limit_hit(REAL_LIMIT, answer)
    answer.write_text("", encoding="utf-8")
    assert v3run.limit_hit(REAL_LIMIT, answer)
    answer.write_text('{"findings": []}', encoding="utf-8")
    assert not v3run.limit_hit(REAL_LIMIT, answer)
    assert not v3run.limit_hit("stream disconnected", tmp_path / "none.json")
    assert reset_at(REAL_LIMIT, NOW) == datetime(2026, 11, 18, 15, 28) + timedelta(days=1)


def test_pinned_codex_copy_wins(tmp_path, monkeypatch):
    """Общий Codex обновляется сам; прогоны идут на закреплённой копии, если она есть."""
    exe = tmp_path / "node_modules" / v3run._BIN
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(v3run, "CODEX_PIN", tmp_path)
    path, env = v3run.codex_exe()
    assert path == str(exe)
    assert env["CODEX_MANAGED_PACKAGE_ROOT"] == str(tmp_path / "node_modules" / "@openai" / "codex")


def test_blind_review_rejects_main_and_takes_spare(tmp_path, monkeypatch):
    """Просмотр по номерам без имени руки: отклонённая основная находка уступает запасной того же прогона."""
    import json

    from zerocycle.bench import v3score

    plan_dir = tmp_path / "pilot"
    (plan_dir / "kz-06.A0.1").mkdir(parents=True)
    contradiction = f("Сведения о грунтовых водах противоречат друг другу. Геологический отчёт отсутствует")
    contradiction["status"], contradiction["category"] = "нарушение", "увязка"
    proper = f("Отсутствует технический отчёт по инженерно-геологическим изысканиям")
    answer = {"findings": [contradiction, proper], "summary": ""}
    (plan_dir / "kz-06.A0.1" / "answer.json").write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    run = {"id": "kz-06.A0.1", "package": "kz-06", "arm": "A0", "k": 1, "status": "ok"}
    monkeypatch.setattr(v3score, "RESULTS", tmp_path)
    monkeypatch.setattr(v3score, "load_runs", lambda name: [run])
    raw = v3score.score_plan("pilot", decided={})
    assert raw["runs"]["kz-06.A0.1"]["score"]["defects"]["kz-06.1"]["finding"] == 0  # «нарушение» — первым
    text, key = v3score.review(raw)
    assert "kz-06.A0.1" not in text and "A0" not in text
    by_kind = {v["kind"]: n for n, v in key.items()}
    (plan_dir / "review_key.json").write_text(json.dumps(key), encoding="utf-8")
    decisions = {by_kind["совпадение"]: {"found": False}, by_kind["запасное"]: {"found": True}}
    (plan_dir / "review_decisions.json").write_text(json.dumps(decisions), encoding="utf-8")
    d = v3score.score_plan("pilot")["runs"]["kz-06.A0.1"]["score"]["defects"]["kz-06.1"]
    assert d["found"] and d["finding"] == 1
    decisions = {by_kind["запасное"]: {"found": False}}  # отклонить запасное — основная остаётся
    (plan_dir / "review_decisions.json").write_text(json.dumps(decisions), encoding="utf-8")
    assert v3score.score_plan("pilot")["runs"]["kz-06.A0.1"]["score"]["defects"]["kz-06.1"]["finding"] == 0


def test_pilot_amendments_28_11():
    """Поправки после пилота (PILOT_V3): задача — и практика экспертизы, у всех рук одинаково; повтор B′ — Ba × 6."""
    assert "на практике требует" in TASK_V3 and "почему\n  экспертиза это потребует" in TASK_V3
    assert prompt_for("A0") == prompt_for("A1") == TASK_V3 and prompt_for("Ba").startswith(TASK_V3)
    again = plan("pilot-b")
    assert [i.arm for i in again] == ["Ba"] * 6 and {i.package for i in again} == set(split()["dev"])
    assert all(i.arm != "Be" for i in plan("main"))
    a1 = plan("pilot-a1")
    assert [i.arm for i in a1] == ["A1"] * 6 and [i.package for i in a1] == [i.package for i in again]


def test_practice_hint_says_what_to_do():
    from zerocycle.mcp.server import INSTRUCTIONS
    from zerocycle.packs.kz.rules import PRACTICE_ACTION

    assert "проверить вручную" in PRACTICE_ACTION and "практика экспертизы РК" in PRACTICE_ACTION
    assert "kz.completeness.expertise, которую ты\nне опроверг" in INSTRUCTIONS


def _scored(runs: dict[str, tuple[str, str, int]]) -> dict:
    """Синтетический итог плана: прогон → (пакет, рука, число находок вне засева)."""
    out = {}
    for rid, (package, arm, n) in runs.items():
        answer = {"findings": [f(f"находка {i}", "оформление") for i in range(n)]}
        score = {"defects": {}, "spare": [], "near": []}
        out[rid] = {"run": {"id": rid, "package": package, "arm": arm}, "answer": answer, "score": score}
    return {"plan": "main", "summary": {}, "runs": out}


def test_freeze_30_11_blind_sizes_and_thresholds():
    """Решения владельца 30.11: δ 0,10, порог точности H5 −0,10, H3 — 1 на 100 листов, выборка 80/80/40."""
    from zerocycle.bench import v3score

    assert (v3score.DELTA, v3score.PRECISION_MARGIN, v3score.H3_MAX) == (0.10, -0.10, 1.0)
    scored = _scored(
        {"kz-10.A0.1": ("kz-10", "A0", 60), "kz-10.A1.1": ("kz-10", "A1", 90), "kz-10.Ba.1": ("kz-10", "Ba", 120)}
    )
    text, key = v3score.blind_sample(scored, v3score.BLIND_MAIN)
    arms = [scored["runs"][k["run"]]["run"]["arm"] for k in key.values()]
    assert (arms.count("A0"), arms.count("A1"), arms.count("Ba")) == (40, 80, 80)
    assert ".A1." not in text and ".Ba." not in text
    small, _ = v3score.blind_sample(_scored({"kz-10.A1.1": ("kz-10", "A1", 5)}), v3score.BLIND_MAIN)
    assert small.count("## ") == 5  # находок меньше выборки — берутся все


def test_h5_outcomes():
    from zerocycle.bench.v3score import outcome

    assert outcome(0.30, (0.15, 0.45), (-0.05, 0.02)) == "подтверждена"
    assert outcome(0.30, (0.15, 0.45), (-0.12, 0.02)) == "не решено"  # точность хуже порога
    assert outcome(0.05, (-0.02, 0.08), (0.0, 0.0)) == "опровергнута"  # прироста δ и больше нет
    assert outcome(0.12, (-0.01, 0.25), (0.0, 0.0)) == "не решено"
    assert outcome(None, None, None) == "не решено"


def test_paired_bootstrap_by_clusters():
    """Одинаковые руки — интервал нулевой; группа пакетов — один кластер."""
    from collections import Counter

    from zerocycle.bench import v3score

    assert v3score.cluster_of("kz-05") == v3score.cluster_of("kz-06") != v3score.cluster_of("kz-09")
    same = {
        "A1": {"kz-09.1": 0.5, "kz-09.2": 1.0, "kz-03.1": 0.0},
        "Ba": {"kz-09.1": 0.5, "kz-09.2": 1.0, "kz-03.1": 0.0},
    }
    stat = v3score._recall_stat(same, "A1", "Ba")
    assert v3score.paired_bootstrap(stat, ["kz-03", "kz-09"], reps=200) == (0.0, 0.0)
    better = {**same, "Ba": {"kz-09.1": 1.0, "kz-09.2": 1.0, "kz-03.1": 1.0}}
    assert v3score._recall_stat(better, "A1", "Ba")(Counter(["kz-03", "kz-09"])) == pytest.approx(1.5 / 3)
    items = [("kz-03", "A1", True), ("kz-09", "Ba", True), ("kz-09", "Ba", False), ("kz-03", "Ba", True)]
    lo, hi = v3score.paired_bootstrap(v3score._precision_stat(items, "A1", "Ba"), ["kz-03", "kz-09"], reps=500)
    assert lo < -0.1 and hi == 0.0


def test_main_run_refuses_without_freeze(tmp_path, monkeypatch):
    """run --plan main сверяет заморозку: расхождение — не начинать и замок не брать."""
    import json

    monkeypatch.setattr(v3run, "FREEZE", tmp_path / "freeze.json")
    monkeypatch.setattr(v3run, "RESULTS", tmp_path)
    state = {"model": "gpt-6.1-sol", "task_sha256": {"A0": "a"}}
    monkeypatch.setattr(v3run, "frozen_state", lambda: dict(state))
    assert "заморозка не сделана" in v3run.freeze_check()[0]
    v3run.FREEZE.write_text(json.dumps({"arms": state}), encoding="utf-8")
    assert v3run.freeze_check() == []
    state["task_sha256"] = {"A0": "b"}
    assert v3run.freeze_check()[0].startswith("task_sha256")
    assert v3run.drive("main") == 2 and not v3run.lock_path().exists()
    assert "основной прогон не начат" in (tmp_path / "driver.log").read_text(encoding="utf-8")


def test_evaluator_kit_is_blind_and_closed(tmp_path, monkeypatch):
    """Папка оценщика: обезличенные review.md и blind.md, что убрано — названо, репозиторий и итоги рук закрыты;
    решения переносятся только целиком и без ошибок."""
    import json
    import sys

    from zerocycle.bench import v3eval

    base = tmp_path / "runs" / "main"
    base.mkdir(parents=True)
    (base / "review.md").write_text("# Просмотр\n\n## 1. совпадение absent — kz-09.1\n- текст\n", encoding="utf-8")
    (base / "blind.md").write_text("# Слепая\n\n## 1. kz-12\n- текст\n", encoding="utf-8")
    (base / "review_key.json").write_text(json.dumps({"1": {}}), encoding="utf-8")
    (base / "blind_key.json").write_text(json.dumps({"1": {}}), encoding="utf-8")
    monkeypatch.setattr(v3eval, "RESULTS", tmp_path / "runs")
    monkeypatch.setattr(v3eval, "A1_SOURCES", ())
    monkeypatch.setattr(v3eval, "arm_python", lambda: sys.executable)
    kit = v3eval.export("main", tmp_path / "kit")
    assert "убран: kz-09.1: «Геологический отчет с.Тауыш ФАП.pdf»" in (kit / "review.md").read_text(encoding="utf-8")
    conf = json.loads((kit / "kit.json").read_text(encoding="utf-8"))
    assert conf["packages"] == split()["heldout"] and (kit / "tool.py").exists() and (kit / "CLAUDE.md").exists()
    deny = json.loads((kit / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["deny"]
    assert {"Read(//c/Projects/**)", "Read(~/.claude/projects/**)", "Read(//c/zc-v3/engine/**)"} <= set(deny)
    (kit / "blind_verdicts.json").write_text(json.dumps({"1": {"verdict": "подтверждено"}}), encoding="utf-8")
    assert v3eval.import_verdicts("main", kit)["blind_verdicts.json"] == ["1: важность «None»"]
    (kit / "blind_verdicts.json").write_text(
        json.dumps({"1": {"verdict": "подтверждено", "weight": "мелочь"}}), encoding="utf-8"
    )
    (kit / "review_decisions.json").write_text(json.dumps({"1": {"found": True}}), encoding="utf-8")
    res = v3eval.import_verdicts("main", kit)
    assert res == {"review_decisions.json": "перенесено: 1", "blind_verdicts.json": "перенесено: 1"}
    assert (base / "blind_verdicts.json").exists()
    with pytest.raises(SystemExit):  # решения уже есть — папку не перезаписывать
        v3eval.export("main", kit)


def test_evaluator_search_joins_broken_designations():
    from zerocycle.bench.v3eval_tool import flat

    assert "СН РК 2.02-01-2023 Пожарная" in flat("СН РК 2.02-01-\n2023\nПожарная")

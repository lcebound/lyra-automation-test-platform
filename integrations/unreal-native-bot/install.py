"""Install the native-tree client adapter into an existing LyraTestAgent plugin."""
from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import shutil


def set_ini_value(path: Path, section: str, key: str, value: str) -> None:
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    current = None
    matches = []
    section_end = None
    for index, line in enumerate(lines):
        if line.strip().startswith("["):
            if current == section and section_end is None:
                section_end = index
            current = line.strip()[1:-1]
        elif current == section and line.split("=", 1)[0].strip() == key:
            matches.append(index)
    if key.startswith("+"):
        if any(lines[index].split("=", 1)[1].strip() == value for index in matches):
            return
        if f"[{section}]" in lines:
            lines.insert(section_end if section_end is not None else len(lines), f"{key}={value}")
        else:
            lines.extend(["", f"[{section}]", f"{key}={value}"])
    elif matches:
        for index in matches:
            lines[index] = f"{key}={value}"
    elif f"[{section}]" in lines:
        lines.insert(section_end if section_end is not None else len(lines), f"{key}={value}")
    else:
        lines.extend(["", f"[{section}]", f"{key}={value}"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project_root", type=Path)
    args = parser.parse_args()
    project = args.project_root.resolve()
    plugin = project / "Plugins/LyraTestAgent"
    if not (project / "LyraStarterGame.uproject").is_file() or not (plugin / "LyraTestAgent.uplugin").is_file():
        parser.error("expected a LyraStarterGame project with the LyraTestAgent plugin")
    source = Path(__file__).resolve().parent
    backup = project / "Saved/NativeBotMigration" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup.mkdir(parents=True, exist_ok=True)
    files = list((source / "Source").rglob("*"))
    for path in files:
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        target = plugin / relative
        if target.exists():
            previous = backup / relative
            previous.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(target, previous)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    build = plugin / "Source/LyraTestAgent/LyraTestAgent.Build.cs"
    text = build.read_text(encoding="utf-8-sig")
    if '"NavigationSystem"' not in text:
        if '"ApplicationCore",' not in text:
            raise RuntimeError("Add NavigationSystem to LyraTestAgent.Build.cs dependencies before installation")
        shutil.copy2(build, backup / "LyraTestAgent.Build.cs")
        build.write_text(text.replace('"ApplicationCore",', '"ApplicationCore",\n\t\t\t"NavigationSystem",'), encoding="utf-8")
    engine = project / "Config/DefaultEngine.ini"
    shutil.copy2(engine, backup / "DefaultEngine.ini")
    set_ini_value(engine, "/Script/Engine.AISystemBase", "bInstantiateAISystemOnClient", "True")
    set_ini_value(engine, "/Script/NavigationSystem.NavigationSystemV1", "bAllowClientSideNavigation", "True")
    game = project / "Config/DefaultGame.ini"
    shutil.copy2(game, backup / "DefaultGame.ini")
    set_ini_value(game, "/Script/UnrealEd.ProjectPackagingSettings", "+DirectoriesToAlwaysCook", '(Path="/ShooterCore/Bot")')
    print(f"Installed native BotClient adapter into {plugin}")
    print(f"Previous files preserved in {backup}")


if __name__ == "__main__":
    main()

"""Хранилище сохранённых конвейеров (JSON-файлы в папке pipelines/)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from jclarity.config import Settings, get_settings
from jclarity.pipeline.models import PipelineSpec

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class PipelineStore:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    @property
    def directory(self) -> Path:
        return self.settings.pipelines_dir

    def _path(self, name: str) -> Path:
        stem = _BAD.sub("_", Path(name.replace("\\", "/")).name).strip(" .")
        if stem.lower().endswith(".json"):
            stem = stem[:-5]
        if not stem:
            raise ValueError("Пустое имя пайплайна.")
        return self.directory / f"{stem[:100]}.json"

    def list(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.directory.is_dir():
            return out
        for p in sorted(self.directory.glob("*.json"), key=lambda x: x.name.lower()):
            try:
                spec = PipelineSpec.model_validate_json(p.read_text(encoding="utf-8"))
            except Exception:
                out.append({"name": p.stem, "description": "(не удалось прочитать файл)", "passes": 0, "valid": False, "mtime": p.stat().st_mtime})
                continue
            # Проект с таймлайном: шейдеры — и общие, и собственные у клипов.
            all_passes = list(spec.passes) + [q for c in spec.clips for q in c.passes]
            shaders = list(dict.fromkeys(x.shader_name for x in all_passes if x.shader_name))
            out.append(
                {
                    "name": p.stem,
                    "title": spec.name,
                    "description": spec.description,
                    "passes": len(all_passes),
                    "shaders": shaders,
                    "format": spec.export.format.value,
                    "project": spec.is_timeline,
                    "clips": len(spec.clips),
                    "layers": len(spec.layers),
                    "valid": True,
                    "mtime": p.stat().st_mtime,
                }
            )
        return out

    def load(self, name: str) -> PipelineSpec:
        p = self._path(name)
        if not p.is_file():
            raise FileNotFoundError(f"Пайплайн «{name}» не найден.")
        return PipelineSpec.model_validate_json(p.read_text(encoding="utf-8"))

    def save(self, name: str, spec: PipelineSpec) -> Path:
        p = self._path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(spec.model_dump_json(indent=2, exclude_none=True), encoding="utf-8")
        tmp.replace(p)
        return p

    def delete(self, name: str) -> bool:
        p = self._path(name)
        if p.is_file():
            p.unlink()
            return True
        return False

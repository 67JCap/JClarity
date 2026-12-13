"""Компилятор шейдеров на базе ``slangc`` (Shader Slang).

Конвейер компиляции::

    исходник (.slang | .glsl)
        └─ preprocess      (Shadertoy-обёртка / апгрейд устаревшего GLSL)
        └─ slangc          (-target glsl, -line-directive-mode none, диагностика в TSV если доступно)
        └─ glsl_adapter    (Vulkan-GLSL → ESSL 3.00 и GLSL 3.30)
        └─ params          (@param + реальные uniform-ы → параметры UI)
        └─ CompileResult   (webgl2_source, desktop_source, диагностика, uniform-ы …)

Результаты кэшируются в памяти и на диске (ключ — хэш исходника, версии slangc и адаптера).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from jclarity.compiler.diagnostics import parse_slang_diagnostics
from jclarity.compiler.glsl_adapter import (
    ADAPTER_VERSION,
    AdapterError,
    adapt_slang_glsl,
    build_desktop_fragment,
    build_webgl2_fragment,
)
from jclarity.compiler.metadata import parse_param_annotations
from jclarity.compiler.models import CompileResult, ShaderDiagnostic, ShaderLanguage
from jclarity.compiler.params import build_ui_params
from jclarity.compiler.preprocess import (
    DEFAULT_SLANG_ENTRY,
    detect_slang_entry,
    prepare_glsl,
    prepare_slang,
)
from jclarity.config import get_settings
from jclarity.tools_locator import SUBPROCESS_FLAGS, find_slangc

_MEM_CACHE_MAX = 256
# Возможности slangc определяются один раз на бинарник на весь процесс (запуск «slangc -h» небыстрый).
_CAPS_CACHE: dict[tuple[str, int], dict[str, Any]] = {}
_CAPS_LOCK = threading.Lock()


class SlangCompiler:
    """Компилятор шейдеров через CLI ``slangc``. Потокобезопасен."""

    def __init__(self, slangc_path: str | None = None, use_cache: bool | None = None) -> None:
        settings = get_settings()
        self._configured_path = slangc_path
        self.default_entry = settings.compiler.entry_point or DEFAULT_SLANG_ENTRY
        self.timeout = settings.compiler.timeout_sec
        self.use_cache = settings.compiler.cache if use_cache is None else use_cache
        self._mem_cache: OrderedDict[str, CompileResult] = OrderedDict()
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ окружение slangc --
    @property
    def slangc_path(self) -> str | None:
        return find_slangc(self._configured_path)

    def _caps(self, slangc: str) -> dict[str, Any]:
        """Версия slangc и поддерживаемые опции (определяются один раз на бинарник)."""
        try:
            mtime = Path(slangc).stat().st_mtime_ns
        except OSError:
            mtime = 0
        key = (slangc, mtime)
        with _CAPS_LOCK:
            cached = _CAPS_CACHE.get(key)
        if cached is not None:
            return cached

        version = ""
        try:
            proc = subprocess.run(
                [slangc, "-v"], capture_output=True, text=True, timeout=10, check=False, creationflags=SUBPROCESS_FLAGS
            )
            out = (proc.stdout or proc.stderr or "").strip().splitlines()
            version = out[0].strip() if out else ""
        except Exception:
            version = ""

        help_text = ""
        try:
            proc = subprocess.run(
                [slangc, "-h"], capture_output=True, text=True, timeout=15, check=False, creationflags=SUBPROCESS_FLAGS
            )
            help_text = (proc.stdout or "") + (proc.stderr or "")
        except Exception:
            help_text = ""

        caps = {
            "version": version or "slangc",
            "machine_readable": "-enable-machine-readable-diagnostics" in help_text,
            "line_directive_mode": "-line-directive-mode" in help_text,
            "diagnostic_color": "-diagnostic-color" in help_text,
        }
        with _CAPS_LOCK:
            _CAPS_CACHE[key] = caps
        return caps

    def is_available(self) -> tuple[bool, str]:
        """(доступен ли slangc, версия или причина недоступности)."""
        path = self.slangc_path
        if not path:
            return False, "Компилятор Slang (slangc) не найден. Запустите install_windows.bat или укажите путь в jclarity.toml."
        try:
            return True, self._caps(path)["version"]
        except Exception as exc:  # pragma: no cover
            return False, f"Не удалось запустить slangc: {exc}"

    # ------------------------------------------------------------------------- команда --
    def build_command(
        self,
        slangc: str,
        input_path: Path,
        output_path: Path,
        reflection_path: Path,
        language: ShaderLanguage,
        entry_point: str,
        include_dirs: list[Path] | None = None,
        caps: dict[str, Any] | None = None,
    ) -> list[str]:
        caps = caps or {}
        cmd = [slangc, str(input_path)]
        if language == ShaderLanguage.GLSL:
            cmd.extend(["-lang", "glsl"])
        cmd.extend(
            [
                "-target",
                "glsl",
                "-entry",
                entry_point,
                "-stage",
                "fragment",
                "-o",
                str(output_path),
                "-reflection-json",
                str(reflection_path),
            ]
        )
        if caps.get("line_directive_mode", True):
            cmd.extend(["-line-directive-mode", "none"])
        if caps.get("machine_readable"):
            cmd.append("-enable-machine-readable-diagnostics")
        elif caps.get("diagnostic_color"):
            cmd.extend(["-diagnostic-color", "never"])
        for inc in include_dirs or []:
            cmd.extend(["-I", str(inc)])
        return cmd

    # --------------------------------------------------------------------------- кэш --
    def _includes_signature(self) -> str:
        """Подпись файлов общей библиотеки (shaders/lib): при их правке кэш должен инвалидироваться."""
        lib = get_settings().shaders_dir / "lib"
        if not lib.is_dir():
            return ""
        parts: list[str] = []
        for p in sorted(lib.rglob("*")):
            if p.is_file() and p.suffix.lower() in (".slang", ".glsl", ".slangh", ".h"):
                st = p.stat()
                parts.append(f"{p.relative_to(lib)}:{st.st_mtime_ns}:{st.st_size}")
        return "|".join(parts)

    def _cache_key(self, text: str, language: ShaderLanguage, entry: str, version: str) -> str:
        h = hashlib.sha256()
        for part in (ADAPTER_VERSION, version, language.value, entry, self._includes_signature(), text):
            h.update(part.encode("utf-8", errors="replace"))
            h.update(b"\x00")
        return h.hexdigest()

    def _disk_cache_path(self, key: str) -> Path:
        return get_settings().cache_dir / "compile" / f"{key}.json"

    def _cache_get(self, key: str) -> CompileResult | None:
        with self._lock:
            hit = self._mem_cache.get(key)
            if hit is not None:
                self._mem_cache.move_to_end(key)
                return hit
        path = self._disk_cache_path(key)
        if path.is_file():
            try:
                result = CompileResult.model_validate_json(path.read_text(encoding="utf-8"))
            except Exception:
                return None
            self._cache_put_mem(key, result)
            return result
        return None

    def _cache_put_mem(self, key: str, result: CompileResult) -> None:
        with self._lock:
            self._mem_cache[key] = result
            self._mem_cache.move_to_end(key)
            while len(self._mem_cache) > _MEM_CACHE_MAX:
                self._mem_cache.popitem(last=False)

    def _cache_put(self, key: str, result: CompileResult) -> None:
        self._cache_put_mem(key, result)
        if result.success:
            path = self._disk_cache_path(key)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(result.model_dump_json(), encoding="utf-8")
                tmp.replace(path)
            except OSError:
                pass

    def clear_cache(self) -> None:
        with self._lock:
            self._mem_cache.clear()
        d = get_settings().cache_dir / "compile"
        if d.is_dir():
            for f in d.glob("*.json"):
                try:
                    f.unlink()
                except OSError:
                    pass

    # ----------------------------------------------------------------------- компиляция --
    def compile(
        self,
        source: str,
        language: ShaderLanguage | str = ShaderLanguage.SLANG,
        entry_point: str | None = None,
        filename_hint: str = "shader",
        use_cache: bool | None = None,
    ) -> CompileResult:
        t0 = time.perf_counter()
        language = ShaderLanguage(language)
        annotations = parse_param_annotations(source)

        prepared = prepare_glsl(source) if language == ShaderLanguage.GLSL else prepare_slang(source)
        if language == ShaderLanguage.GLSL:
            effective_entry = entry_point or "main"
        else:
            effective_entry = entry_point or detect_slang_entry(source, self.default_entry)

        def _elapsed() -> float:
            return round((time.perf_counter() - t0) * 1000.0, 2)

        slangc = self.slangc_path
        if not slangc:
            return CompileResult(
                success=False,
                language=language,
                entry_point=effective_entry,
                diagnostics=[
                    ShaderDiagnostic(
                        severity="error",
                        code="SLANG_NOT_FOUND",
                        message=(
                            "Компилятор Slang (slangc) не найден. Запустите install_windows.bat "
                            "(или install.sh), либо укажите путь в jclarity.toml / JCLARITY_SLANGC_PATH."
                        ),
                        source="jclarity",
                    )
                ],
                uniforms=annotations,
                compile_time_ms=_elapsed(),
                mode=prepared.mode,
            )

        caps = self._caps(slangc)
        version = caps["version"]
        key = self._cache_key(prepared.text, language, effective_entry, version)
        if (self.use_cache if use_cache is None else use_cache):
            hit = self._cache_get(key)
            if hit is not None:
                return hit.model_copy(update={"cache_hit": True, "compile_time_ms": _elapsed()})

        # Понятная ошибка вместо загадочного «undefined identifier» при отсутствии точки входа.
        if not re.search(rf"\b{re.escape(effective_entry)}\b", prepared.text):
            hint = (
                f'Не найдена точка входа «{effective_entry}». Добавьте функцию с атрибутом [shader("fragment")] '
                f"или укажите имя в поле «Точка входа»."
                if language == ShaderLanguage.SLANG
                else "В GLSL-шейдере не найдена функция void main()."
            )
            return CompileResult(
                success=False,
                language=language,
                entry_point=effective_entry,
                diagnostics=[ShaderDiagnostic(severity="error", code="JC002", message=hint, source="jclarity")],
                uniforms=annotations,
                compile_time_ms=_elapsed(),
                slangc_version=version,
                mode=prepared.mode,
                notes=prepared.notes,
            )

        suffix = ".glsl" if language == ShaderLanguage.GLSL else ".slang"
        include_dirs = [get_settings().shaders_dir] if get_settings().shaders_dir.is_dir() else []
        with tempfile.TemporaryDirectory(prefix="jclarity_slang_") as tmp_dir:
            tmp = Path(tmp_dir)
            in_file = tmp / f"shader{suffix}"
            out_file = tmp / "shader.out.glsl"
            refl_file = tmp / "shader.reflect.json"
            in_file.write_text(prepared.text, encoding="utf-8")

            cmd = self.build_command(slangc, in_file, out_file, refl_file, language, effective_entry, include_dirs, caps)
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout,
                    check=False,
                    cwd=tmp,
                    creationflags=SUBPROCESS_FLAGS,
                )
            except subprocess.TimeoutExpired:
                return CompileResult(
                    success=False,
                    language=language,
                    entry_point=effective_entry,
                    diagnostics=[
                        ShaderDiagnostic(
                            severity="error",
                            code="JC003",
                            message=f"slangc не уложился в {self.timeout:.0f} с (слишком сложный шейдер?).",
                            source="jclarity",
                        )
                    ],
                    uniforms=annotations,
                    compile_time_ms=_elapsed(),
                    slangc_version=version,
                    mode=prepared.mode,
                )

            diagnostics = parse_slang_diagnostics((proc.stderr or "") + "\n" + (proc.stdout or ""), prepared.line_offset)
            raw_glsl = out_file.read_text(encoding="utf-8", errors="replace") if out_file.exists() else ""
            reflection: dict[str, Any] | None = None
            if refl_file.exists():
                try:
                    reflection = json.loads(refl_file.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    reflection = None

        success = proc.returncode == 0 and bool(raw_glsl.strip())
        if proc.returncode != 0 and not any(d.severity == "error" for d in diagnostics):
            diagnostics.append(
                ShaderDiagnostic(
                    severity="error",
                    message=(proc.stderr or proc.stdout or f"slangc завершился с кодом {proc.returncode}").strip()[:2000],
                )
            )

        webgl2 = desktop = ""
        gl_uniforms = []
        uniforms = annotations
        if success:
            try:
                adapted = adapt_slang_glsl(raw_glsl)
                webgl2 = build_webgl2_fragment(adapted)
                desktop = build_desktop_fragment(adapted)
                gl_uniforms = adapted.uniforms
                uniforms, warns = build_ui_params(annotations, gl_uniforms)
                # Предупреждения про @param привязываем к строке аннотации.
                for w in warns:
                    m = re.search(r"«([^»]+)»", w.message)
                    if m:
                        for i, line in enumerate(source.splitlines(), start=1):
                            if "@param" in line and re.search(rf"@param\s+{re.escape(m.group(1))}\b", line):
                                w.line = i
                                break
                diagnostics.extend(warns)
            except AdapterError as exc:
                success = False
                diagnostics.append(
                    ShaderDiagnostic(severity="error", code=exc.code, message=exc.message, source="adapter")
                )

        result = CompileResult(
            success=success,
            language=language,
            entry_point=effective_entry,
            webgl2_source=webgl2,
            desktop_source=desktop,
            glsl_source=desktop,
            raw_glsl=raw_glsl,
            diagnostics=diagnostics,
            uniforms=uniforms,
            gl_uniforms=gl_uniforms,
            reflection=reflection,
            compile_time_ms=_elapsed(),
            slangc_version=version,
            cache_hit=False,
            source_hash=key[:16],
            mode=prepared.mode,
            notes=prepared.notes,
        )
        if self.use_cache if use_cache is None else use_cache:
            self._cache_put(key, result)
        return result

    def compile_file(self, path: Path, use_cache: bool | None = None) -> CompileResult:
        language = language_for_name(path.name)
        return self.compile(path.read_text(encoding="utf-8"), language=language, filename_hint=path.stem, use_cache=use_cache)


def language_for_name(name: str) -> ShaderLanguage:
    return ShaderLanguage.GLSL if Path(name).suffix.lower() in (".glsl", ".frag", ".fs") else ShaderLanguage.SLANG

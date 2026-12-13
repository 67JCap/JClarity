"""Разбор диагностики ``slangc``.

Новые версии Slang (2026.x) по умолчанию печатают ошибки в «богатом» формате::

    error[E30015]: undefined identifier
     --> shader.slang:8:15
      |
    8 | float x = undefined_thing * 2.0;
      |           ^^^^^^^^^^^^^^^ undefined identifier 'undefined_thing'.

Старые версии печатают ``shader.slang(8,15): error 30015: undefined identifier ...``.
Кроме того, есть «машиночитаемый» режим ``-enable-machine-readable-diagnostics`` —
строки с табуляцией: ``CODE\\tseverity\\tfile\\tline\\tcol\\tendline\\tendcol\\tmessage``.

Парсер понимает все три формата, поэтому работает с любой версией slangc.
"""

from __future__ import annotations

import re

from jclarity.compiler.models import ShaderDiagnostic

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# Классический формат: file(12,5): error 30015: message
_CLASSIC_RE = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+)(?:\s*,\s*(?P<col>\d+))?\)\s*:\s*"
    r"(?P<sev>fatal error|error|warning|note)\s*(?P<code>[A-Za-z]*\d+)?\s*:\s*(?P<msg>.*)$",
    re.IGNORECASE,
)
# Богатый формат: заголовок и строка с местоположением.
_RICH_HEAD_RE = re.compile(r"^(?P<sev>error|warning|note|fatal error)(?:\[(?P<code>[A-Za-z0-9]+)\])?:\s*(?P<msg>.*)$", re.IGNORECASE)
_RICH_LOC_RE = re.compile(r"^\s*-->\s*(?P<file>.*?):(?P<line>\d+):(?P<col>\d+)\s*$")
_RICH_LABEL_RE = re.compile(r"^\s*\|\s*(?P<pad>\s*)(?P<carets>\^+)\s*(?P<label>.*)$")

_SEVERITIES = {"error", "warning", "note", "fatal error"}


def _norm_sev(sev: str) -> str:
    sev = sev.lower()
    return "error" if sev == "fatal error" else sev


def _parse_machine_readable(lines: list[str], line_offset: int) -> list[ShaderDiagnostic] | None:
    """TSV: CODE, severity, file, line, col, endline, endcol, message. Возвращает None, если формат не тот."""
    diags: list[ShaderDiagnostic] = []
    matched = 0
    for raw in lines:
        parts = raw.split("\t")
        if len(parts) < 8:
            continue
        sev = parts[1].strip().lower()
        if sev not in _SEVERITIES and sev != "span":
            continue
        matched += 1
        code, _, _file, line_s, col_s, eline_s, ecol_s = (p.strip() for p in parts[:7])
        message = "\t".join(parts[7:]).strip()

        def _i(s: str) -> int:
            return int(s) if s.isdigit() else 0

        if sev == "span":
            # Подпись к предыдущей диагностике: добавляем как detail, если отличается.
            if diags and message and message != diags[-1].message and not diags[-1].detail:
                diags[-1].detail = message
            continue
        line = _i(line_s)
        diags.append(
            ShaderDiagnostic(
                severity=_norm_sev(sev),
                line=max(0, line - line_offset) if line else 0,
                column=_i(col_s),
                end_line=max(0, _i(eline_s) - line_offset) if _i(eline_s) else 0,
                end_column=_i(ecol_s),
                code=code,
                message=message,
            )
        )
    return diags if matched else None


def parse_slang_diagnostics(text: str, line_offset: int = 0) -> list[ShaderDiagnostic]:
    """Разбирает stderr/stdout ``slangc`` в список диагностик.

    ``line_offset`` — сколько строк было добавлено в начало исходника (префикс Shadertoy и т.п.);
    номера строк в диагностике сдвигаются назад, чтобы указывать на код пользователя.
    """
    text = _ANSI_RE.sub("", text or "")
    lines = text.replace("\r\n", "\n").split("\n")

    tsv = _parse_machine_readable(lines, line_offset)
    if tsv is not None:
        return tsv

    diags: list[ShaderDiagnostic] = []
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        stripped = line.strip()
        if not stripped or stripped in ("---'", "--'", "-'", "'"):
            i += 1
            continue

        m = _CLASSIC_RE.match(stripped)
        if m:
            ln = int(m.group("line"))
            diags.append(
                ShaderDiagnostic(
                    severity=_norm_sev(m.group("sev")),
                    line=max(1, ln - line_offset) if ln else 0,
                    column=int(m.group("col") or 0),
                    code=(m.group("code") or "").lstrip("E"),
                    message=m.group("msg").strip(),
                )
            )
            i += 1
            continue

        h = _RICH_HEAD_RE.match(stripped)
        if h:
            diag = ShaderDiagnostic(
                severity=_norm_sev(h.group("sev")),
                code=(h.group("code") or ""),
                message=h.group("msg").strip(),
            )
            j = i + 1
            # Читаем блок до следующего заголовка или разделителя.
            while j < len(lines):
                nxt = lines[j].rstrip()
                if not nxt.strip() or nxt.strip() in ("---'", "--'", "-'", "'") or _RICH_HEAD_RE.match(nxt.strip()):
                    break
                loc = _RICH_LOC_RE.match(nxt)
                if loc:
                    ln = int(loc.group("line"))
                    diag.line = max(1, ln - line_offset)
                    diag.column = int(loc.group("col"))
                else:
                    lab = _RICH_LABEL_RE.match(nxt)
                    if lab:
                        if diag.column:
                            diag.end_column = diag.column + len(lab.group("carets"))
                            diag.end_line = diag.line
                        label = lab.group("label").strip()
                        if label and label != diag.message and not diag.detail:
                            diag.detail = label
                j += 1
            diags.append(diag)
            i = j
            continue

        # Всё остальное, что похоже на сообщение об ошибке без местоположения.
        low = stripped.lower()
        if "error" in low or "warning" in low:
            sev = "warning" if "warning" in low and "error" not in low else "error"
            diags.append(ShaderDiagnostic(severity=sev, message=stripped))
        i += 1
    return diags

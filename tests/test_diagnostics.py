"""Разбор диагностики slangc во всех трёх форматах (новый TSV, «богатый», классический)."""

from jclarity.compiler.diagnostics import parse_slang_diagnostics


def test_machine_readable_tsv(fixtures):
    diags = parse_slang_diagnostics((fixtures / "diag_tsv.txt").read_text(encoding="utf-8"))
    errors = [d for d in diags if d.severity == "error"]
    assert [(d.line, d.column, d.end_column) for d in errors] == [(11, 1, 2), (8, 15, 30)]
    assert errors[0].code == "E20001" and errors[0].message == "unexpected token"
    assert "expected ';'" in errors[0].detail            # подпись span склеена с основной диагностикой
    assert any(d.severity == "warning" for d in diags)


def test_rich_format(fixtures):
    diags = parse_slang_diagnostics((fixtures / "diag_rich.txt").read_text(encoding="utf-8"))
    assert [(d.line, d.column) for d in diags] == [(11, 1), (8, 15)]
    assert diags[1].message == "undefined identifier"
    assert diags[1].end_column == 15 + len("^^^^^^^^^^^^^^^")


def test_classic_format(fixtures):
    diags = parse_slang_diagnostics((fixtures / "diag_classic.txt").read_text(encoding="utf-8"))
    assert diags[0].severity == "error" and (diags[0].line, diags[0].column, diags[0].code) == (14, 5, "30015")
    assert diags[1].severity == "warning" and diags[1].line == 20


def test_line_offset_maps_back_to_user_code():
    diags = parse_slang_diagnostics("E1\terror\tf\t25\t3\t25\t9\tboom", line_offset=15)
    assert diags[0].line == 10 and diags[0].end_line == 10


def test_ansi_and_unlocated_messages():
    diags = parse_slang_diagnostics("\x1b[31merror[E00063]: unknown option\x1b[0m")
    assert diags and diags[0].severity == "error" and diags[0].line == 0

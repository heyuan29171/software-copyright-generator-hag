from unittest.mock import patch
from hag.comments import strip_comments
from hag.pipeline import run_code_pipeline
from hag.render_pdf import HeaderSpec


def test_trailing_literals():
    for suffix, statement, token in [
        (".sh", 'echo "x # y"', "#"),
        (".sql", "select 'x -- y';", "--"),
        (".rb", 'puts "x # y"', "#"),
    ]:
        out = strip_comments(statement + " " + token + " note\n", suffix)
        assert out.text.strip() == statement


def test_selection_manifest(tmp_path):
    for name in ("app.py","core.py"):
        (tmp_path / name).write_text("".join(f"x{i} = {i}\n" for i in range(2000)))
    result=run_code_pipeline(tmp_path,tmp_path/"unused.pdf",HeaderSpec("Sample","V1.0"),render=False)
    assert result.manifest()["selected_files"] == {"app.py":1500, "core.py":1500}
    assert not (tmp_path/"unused.pdf").exists()


def test_profiles(tmp_path):
    import tkinter as tk
    from hag.gui import App
    try:
        root = tk.Tk()
    except tk.TclError:
        import pytest
        pytest.skip("Tk display unavailable")
    root.withdraw()
    try:
        app = App(root)
        profile = str(tmp_path / "demo.hag.json")
        app.name_var.set("demo")
        app.functions_text.insert("1.0","test")
        app.drop_cjk_var.set(True)
        state = app._collect_state()
        with patch("hag.gui.filedialog.asksaveasfilename",return_value=profile):
            app._save_profile()
        app.name_var.set("changed")
        app.drop_cjk_var.set(False)
        with patch("hag.gui.filedialog.askopenfilename",return_value=profile):
            app._load_profile()
        assert app._collect_state() == state
        assert app.drop_cjk_var.get()
    finally:
        root.destroy()

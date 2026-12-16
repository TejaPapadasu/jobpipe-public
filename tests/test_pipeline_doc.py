"""docs/PIPELINE.md must list every module, so the diagram can't silently fall behind the code."""

from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_every_module_is_in_the_pipeline_doc():
    doc = (ROOT / "docs" / "PIPELINE.md").read_text()
    missing = []
    for path in sorted((ROOT / "jobpipe").rglob("*.py")):
        if path.name in ("__init__.py", "__main__.py"):
            continue
        rel = path.relative_to(ROOT).as_posix()
        if rel not in doc and path.name not in doc:
            missing.append(rel)
    assert not missing, f"add these modules to docs/PIPELINE.md (diagram + table): {missing}"

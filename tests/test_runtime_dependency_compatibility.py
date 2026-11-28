from pathlib import Path


def test_runtime_dependency_constraints_keep_pyarrow_compatible_with_numpy():
    requirements = Path("requirements.txt").read_text(encoding="utf-8").splitlines()
    active = [line.split("#", 1)[0].strip() for line in requirements]

    assert "numpy<2.0" in active
    assert "pyarrow>=21.0.0,<26.0.0" in active

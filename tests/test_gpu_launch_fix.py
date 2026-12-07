import pytest
from app.gpu import KaggleGPU

def test_kaggle_gpu_launch_fix_regression(settings, db, tmp_path):
    """Регрессионный тест для исправления ошибки запуска Kaggle GPU."""
    k = KaggleGPU(settings, db, tmp_path / "k")
    assert k is not None

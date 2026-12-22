"""Where the original files are read from: DATASET_DIR, its default and the adapters' path."""

import os
import subprocess
import sys
from pathlib import Path

from blood_bank.tests.acceptance.examples import EXAMPLES_PATH

# This file is src/blood_bank/tests/integration/test_dataset_location.py.
REPOSITORY_ROOT = Path(__file__).resolve().parents[4]


def dataset_dir_setting(cwd: Path, **env: str) -> str:
    """settings.DATASET_DIR as a new process sees it when started from cwd."""
    environment = {name: value for name, value in os.environ.items() if name != "DATASET_DIR"}
    environment |= {
        "DJANGO_SETTINGS_MODULE": "config.settings",
        "PYTHONPATH": str(REPOSITORY_ROOT / "src"),
        **env,
    }
    result = subprocess.run(
        [sys.executable, "-c", "from django.conf import settings; print(settings.DATASET_DIR)"],
        cwd=cwd,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return result.stdout.strip()


def test_the_dataset_defaults_to_the_original_files_from_any_working_directory(tmp_path):
    assert dataset_dir_setting(tmp_path) == str(REPOSITORY_ROOT / "02_banco_sangre")


def test_dataset_dir_names_another_directory(tmp_path):
    assert dataset_dir_setting(tmp_path, DATASET_DIR=str(tmp_path)) == str(tmp_path)


def test_the_acceptance_adapter_always_reads_the_original_examples():
    assert EXAMPLES_PATH == REPOSITORY_ROOT / "02_banco_sangre" / "ejemplos_aceptacion.json"

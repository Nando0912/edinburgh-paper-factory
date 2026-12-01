"""install.sh details that only show on a clean computer."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_opencv_is_swapped_for_the_headless_build():
    """opencv-python needs libGL.so.1, missing on minimal Ubuntu, servers and WSL (seen in a clean container)."""
    text = (ROOT / "install.sh").read_text()
    m = re.search(r"^headless_requirements\(\) \{\n(.*?)\n\}", text, re.M | re.S)
    assert m, "install.sh must define headless_requirements()"
    sample = "numpy\nopencv-python\nopencv-python==4.10.0.84\nopencv-python-headless\nPyMuPDF\n"
    out = subprocess.run(["sh", "-c", m.group(0) + "\nheadless_requirements"], input=sample,
                         capture_output=True, text=True)
    assert out.stdout.splitlines() == ["numpy", "opencv-python-headless", "opencv-python-headless==4.10.0.84",
                                       "opencv-python-headless", "PyMuPDF"]
    assert "headless_requirements <" in text

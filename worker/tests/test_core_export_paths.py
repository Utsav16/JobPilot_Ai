"""The dashboard export never shows the machine's folders: paths under the repository become repo-relative."""
from jobpilot.config import REPO_ROOT
from jobpilot.export import _prefixes, _repo_relative


def test_paths_under_the_repo_become_relative_everywhere_in_a_row():
    win = str(REPO_ROOT.resolve()) + "\\data\\demo\\resumes\\cv.html"
    row = {"html_path": win, "checks": {"files": [REPO_ROOT.resolve().as_posix() + "/data/screens/a.png"]},
           "url": "https://jobs.example/1", "n": 3}
    out = _repo_relative(row, _prefixes())
    assert out["html_path"] == "data/demo/resumes/cv.html"
    assert out["checks"]["files"] == ["data/screens/a.png"]
    assert out["url"] == "https://jobs.example/1" and out["n"] == 3

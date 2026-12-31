"""Exercise the read-only source fetcher with a fully offline GitHub stub."""
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = b"separate R SDK source fixture"


@pytest.mark.parametrize("bad_digest", [False, True])
@pytest.mark.parametrize("new_release", [False, True])
def test_fetcher_uses_r_channel_and_verifies_its_digest(tmp_path: Path, bad_digest: bool, new_release: bool) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "gh-calls.jsonl"
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n" + dedent('''
        import hashlib, json, os, sys
        from pathlib import Path
        args = sys.argv[1:]
        with Path(os.environ["FAKE_GH_LOG"]).open("a") as stream:
            stream.write(json.dumps(args) + "\\n")
        if args == ["auth", "status"]:
            raise SystemExit(0)
        new_release = os.environ["FAKE_GH_NEW_RELEASE"] == "1"
        if args[0] == "api":
            expression = args[args.index("--jq") + 1]
            assert "repos/GBeurier/nirs4all/releases?per_page=100" in args
            assert "^r-v" in expression and "^nirs4all_" in expression
            if new_release:
                print("r-v0.7.3")
            raise SystemExit(0)
        repo = args[args.index("-R") + 1]
        expected_repo = "GBeurier/nirs4all" if new_release else "GBeurier/nirs4all-r"
        if repo != expected_repo:
            raise SystemExit(1)
        payload = b"separate R SDK source fixture"
        filename = "nirs4all_0.7.3.tar.gz"
        if args[:2] == ["release", "download"]:
            (Path(args[args.index("--dir") + 1]) / filename).write_bytes(payload)
        elif "tagName" in args:
            print("v0.7.3")
        elif args[-1] == ".assets[].name":
            print(filename)
        else:
            digest = "0" * 64 if os.environ["FAKE_GH_BAD_DIGEST"] == "1" else hashlib.sha256(payload).hexdigest()
            print("sha256:" + digest)
    '''))
    gh.chmod(0o700)
    out = tmp_path / "downloads"
    environment = {key: value for key, value in os.environ.items() if key not in {"GH_TOKEN", "GITHUB_TOKEN"}}
    environment.update(PATH=str(bin_dir) + os.pathsep + os.environ["PATH"], FAKE_GH_LOG=str(log),
                       FAKE_GH_BAD_DIGEST="1" if bad_digest else "0", N4A_OWNER="GBeurier",
                       FAKE_GH_NEW_RELEASE="1" if new_release else "0")
    result = subprocess.run(["bash", str(ROOT / "scripts/fetch-cran-tarballs.sh"), str(out)],
                            cwd=tmp_path, env=environment, text=True, capture_output=True, check=False)
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    expected_repo = "GBeurier/nirs4all" if new_release else "GBeurier/nirs4all-r"
    expected_tag = "r-v0.7.3" if new_release else "v0.7.3"
    assert any(call[:3] == ["release", "download", expected_tag] and expected_repo in call for call in calls)
    assert not any("GBeurier/nirs4all-core" in call for call in calls)
    if bad_digest:
        assert result.returncode != 0 and "checksum mismatch" in result.stderr
        assert not (out / "SHA256SUMS").exists()
    else:
        assert result.returncode == 0, result.stderr
        assert (out / "nirs4all_0.7.3.tar.gz").read_bytes() == SOURCE
        assert hashlib.sha256(SOURCE).hexdigest() in (out / "SHA256SUMS").read_text()
        notes = (out / "CRAN-optional-comments.md").read_text()
        assert "not a CRAN-ready verdict" in notes
        assert "24,664,283" not in notes

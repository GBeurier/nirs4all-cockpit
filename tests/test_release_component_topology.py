"""Independently versioned components retain registry and repository identities."""
from pathlib import Path

import pytest

from cockpit import cli, version
from cockpit import reconcile as rec
from cockpit.model import (
    ActionsStats,
    CodeStats,
    Downloads,
    Issues,
    PackageSource,
    PackageStatus,
    RepoStats,
    Snapshot,
    TargetStatus,
)

ROOT = Path(__file__).resolve().parents[1]


def component():
    return next(p for p in rec.load_targets(ROOT / "ops/targets.yaml").packages if p.id == "n4m")


def test_n4m_component_reads_its_actual_cargo_manifest_and_safe_workflow():
    package = component()
    assert package.repo == "nirs4all-methods"
    assert package.tag_prefix == "n4m-v"
    assert package.source_of_truth.strategy == "cargo_package"
    assert package.source_of_truth.path == "bindings/rust/n4m/Cargo.toml"
    target, = package.targets
    assert (target.registry, target.name, target.state) == ("crates", "n4m", "tracked")
    assert target.workflow.file == "release-n4m-crate.yml"
    assert target.workflow.trigger == "tag"
    assert target.workflow.danger == "safe"
    assert target.workflow.publishes_on_dispatch is False
    assert target.workflow.inputs == []


def test_namespaced_tags_sort_numerically_and_exclude_prereleases():
    tags = ["v9.9.9", "n4m-v0.9.0", "n4m-v0.10.0", "n4m-v0.11.0rc1", "n4m-notes"]
    assert rec._latest_prod_tag(tags, "n4m-v") == "n4m-v0.10.0"
    assert rec._latest_any_tag(tags, "n4m-v") == "n4m-v0.11.0rc1"
    assert rec._latest_prod_tag(tags) == "v9.9.9"


@pytest.mark.parametrize("manifest,flags", [("0.4.0", []), ("0.5.0", ["source_ahead"])])
def test_component_namespace_is_not_part_of_registry_version(monkeypatch, manifest, flags):
    monkeypatch.setattr(rec, "_source_versions", lambda *a, **kw: {
        "manifest_version": manifest, "latest_prod_tag": "n4m-v0.4.0", "latest_any_tag": "n4m-v0.4.0",
    })
    monkeypatch.setattr(rec.code_stats, "scan", lambda *a, **kw: None)

    def registry_result(owner, package, target, expected, *, no_network):
        assert expected == "0.4.0"
        state = version.classify(expected, "0.4.0", http_status=200, transient_error=False,
                                 excluded=False, planned=False)
        return TargetStatus(registry=target.registry, name=target.name, status=state, published_version="0.4.0")

    monkeypatch.setattr(rec, "_reconcile_target", registry_result)
    result = rec._reconcile_package("GBeurier", component(), no_network=True)
    assert result.rollup == "green"
    assert result.source.latest_prod_tag == "n4m-v0.4.0"
    assert result.source.expected_prod_version == "0.4.0"
    assert result.flags == flags


def test_components_count_shared_repository_stats_once_and_downloads_separately():
    packages = [PackageStatus(
        id=name, repo="nirs4all-methods", source=PackageSource(), rollup="green",
        issues=Issues(open=2), repo_stats=RepoStats(stars=3, forks=4, watchers=5, open_prs=7),
        code_stats=CodeStats(loc_code=6, loc_total=7, files=8, tests=9),
        actions_stats=ActionsStats(total_runs=10),
        targets=[TargetStatus(registry=registry, name=name, status="green", downloads=Downloads(last_month=11))],
    ) for name, registry in [("nirs4all-methods", "pypi"), ("n4m", "crates")]]
    totals = rec._compute_totals(packages)
    assert totals.model_dump() == {
        "packages": 2, "repos": 1, "stars": 3, "forks": 4, "watchers": 5, "open_issues": 2,
        "open_prs": 7, "loc_code": 6, "loc_total": 7, "tests": 9, "files": 8, "workflow_runs": 10,
        "downloads_last_month": 22,
    }


def test_cli_carry_forward_keeps_repository_totals_deduplicated():
    packages = [PackageStatus(
        id=name, repo="shared", source=PackageSource(), rollup="green", targets=[],
        issues=Issues(open=3), repo_stats=RepoStats(stars=8, open_prs=2),
        actions_stats=ActionsStats(total_runs=12),
    ) for name in ["product", "component"]]
    snap = Snapshot(generated_at="2026-10-29T00:00:00Z", generator={}, packages=packages, summary={})
    cli._carry_forward_public_signals(snap, {"packages": []})
    assert snap.totals.open_issues == 3
    assert snap.totals.open_prs == 2
    assert snap.totals.stars == 8
    assert snap.totals.workflow_runs == 12
    assert snap.totals == rec._compute_totals(packages)


def test_preflight_tracks_verified_publication_surfaces_and_domains_its_actual_owner():
    inventory = rec.load_targets(ROOT / "ops/targets.yaml")
    preflight = next(p for p in inventory.packages if p.id == "nirs4all-preflight")
    assert preflight.repo == preflight.issues_repo == "nirs4all-preflight"
    assert preflight.source_of_truth.strategy == "cargo_workspace"
    assert {(t.registry, t.name) for t in preflight.targets} == {
        ("npm", "@nirs4all/preflight"), ("crates", "nirs4all-preflight"),
        ("github-release", "nirs4all-preflight"), ("pages", "nirs4all-preflight"),
        ("pypi", "nirs4all-preflight"),
    }
    domains = next(p for p in inventory.packages if p.id == "nirs4all-domains")
    assert domains.owner == "dcornet"
    assert domains.targets == []
    assert rec._rollup([]) == "excluded"


def test_owner_override_reaches_source_collection_and_snapshot(monkeypatch):
    inventory = rec.load_targets(ROOT / "ops/targets.yaml")
    domains = next(p for p in inventory.packages if p.id == "nirs4all-domains")
    seen = []

    def source(owner, package, *, no_network):
        seen.append((owner, package.repo))
        return {"manifest_version": "0.1.0-alpha.16"}

    monkeypatch.setattr(rec, "_source_versions", source)
    monkeypatch.setattr(rec.code_stats, "scan", lambda *a, **kw: None)
    status = rec._reconcile_package("GBeurier", domains, no_network=True)
    assert seen == [("dcornet", "nirs4all-domains")]
    assert status.owner == "dcornet"
    assert status.rollup == "excluded"


def _release(tag, date, *assets, draft=False, prerelease=False):
    return {
        "tag_name": tag,
        "published_at": date,
        "draft": draft,
        "prerelease": prerelease,
        "assets": [{"name": name, "download_count": count} for name, count in assets],
    }


@pytest.mark.parametrize("with_new_r", [False, True])
def test_unified_r_channel_keeps_legacy_source_until_new_asset(monkeypatch, with_new_r):
    package = next(p for p in rec.load_targets(ROOT / "ops/targets.yaml").packages if p.id == "nirs4all-r")
    target = next(t for t in package.targets if t.registry == "github-release")
    current = [
        _release("1.11.0", "2026-12-30", ("nirs4all-1.11.0.tar.gz", 100)),
        _release("matlab-v0.11.2", "2026-12-31", ("nirs4all-matlab-octave-0.11.2.zip", 20)),
        _release("r-v0.12.2", "2027-01-15", ("nirs4all_0.12.2.tar.gz", 99), draft=True),
        _release("r-v0.12.3", "2027-01-16", ("nirs4all_0.12.3.tar.gz", 99), prerelease=True),
    ]
    if with_new_r:
        current.extend([
            _release("r-v0.12.1", "2027-01-01", ("nirs4all_0.12.1.tar.gz", 3), ("checksums.txt", 20)),
            _release("r-v0.11.0", "2027-01-03", ("nirs4all_0.11.0.tar.gz", 2)),
        ])
    old = [_release("v0.12.0", "2026-12-29", ("nirs4all_0.12.0.tar.gz", 11))]

    def get_json(url, **kwargs):
        if "/nirs4all/releases?" in url:
            return 200, current, None
        if "/nirs4all-r/releases?" in url:
            return 200, old, None
        pytest.fail(f"unexpected request: {url}")

    monkeypatch.setattr(rec.github, "get_json", get_json)
    expected = "0.12.1" if with_new_r else "0.12.0"
    result = rec._reconcile_github_release("GBeurier", package, target, expected, no_network=False)
    assert result.status == "green"
    assert result.published_version == expected
    assert result.downloads.total == (5 if with_new_r else 11)
    assert result.evidence.version_endpoint.endswith("/nirs4all/releases" if with_new_r else "/nirs4all-r/releases")


@pytest.mark.parametrize("new_tag", [None, "core-python-v0.11.3"])
def test_wheel_source_uses_own_manifest_and_legacy_until_own_tag(monkeypatch, new_tag):
    package = next(p for p in rec.load_targets(ROOT / "ops/targets.yaml").packages
                   if p.id == "nirs4all-core-python")
    tags = ["1.11.0", "core-v0.15.0", "npm-v0.13.3", "r-v0.20.0"]
    tag_repos = []

    def manifest(**kwargs):
        assert (kwargs["repo"], kwargs["path"]) == ("nirs4all", "core/bindings/python/pyproject.toml")
        return "0.11.4"

    def all_tags(owner, repo):
        if repo == "nirs4all":
            return [*tags, new_tag] if new_tag else tags
        assert repo == "nirs4all-core"
        return ["v0.11.2", "v0.11.3-rc.1"]

    def tag_fact(owner, repo, tag):
        tag_repos.append((repo, tag))
        return {"tagged_at": "2026-12-30"}

    monkeypatch.setattr(rec.local_manifests, "read_manifest_version", manifest)
    monkeypatch.setattr(rec.github, "tags", all_tags)
    monkeypatch.setattr(rec.github, "tag_fact", tag_fact)
    monkeypatch.setattr(rec.github, "default_branch_commit", lambda *a: {"branch": "main", "sha": "abc"})
    monkeypatch.setattr(rec.github, "commits_ahead", lambda *a: 3)
    facts = rec._source_versions("GBeurier", package, no_network=False)
    source_repo = "nirs4all" if new_tag else "nirs4all-core"
    assert tag_repos == [(source_repo, new_tag or "v0.11.2")]
    assert facts["latest_prod_tag_repo"] == source_repo
    assert facts["latest_any_tag"] == (new_tag or "v0.11.3-rc.1")
    assert facts["commits_ahead_of_latest_prod_tag"] == (3 if new_tag else None)


def test_scoped_release_api_failure_stays_unknown(monkeypatch):
    package = next(p for p in rec.load_targets(ROOT / "ops/targets.yaml").packages if p.id == "nirs4all-core")
    target = next(t for t in package.targets if t.registry == "github-release")

    def get_json(url, **kwargs):
        assert "/nirs4all/releases?" in url
        return 503, None, "service unavailable"

    monkeypatch.setattr(rec.github, "get_json", get_json)
    monkeypatch.setattr(rec.github, "_gh_api_json", lambda endpoint: None)
    result = rec._reconcile_github_release("GBeurier", package, target, "0.11.2", no_network=False)
    assert result.status == "unknown"
    assert result.downloads.total is None


def test_scoped_release_pages_past_unrelated_releases_without_inventing_downloads(monkeypatch):
    queries = []
    unrelated = _release("2.0.0", "2027-01-02", ("nirs4all-2.0.0.tar.gz", 102))
    matlab = _release("matlab-v0.11.3", "2027-01-01", ("nirs4all-matlab-octave-0.11.3.zip", None))

    def get_json(url, **kwargs):
        queries.append(url)
        return 200, [unrelated] * 100 if len(queries) == 1 else [matlab], None

    monkeypatch.setattr(rec.github, "get_json", get_json)
    facts = rec.github.channel_release_fact(
        "GBeurier", "nirs4all", tag_prefix="matlab-v", asset_pattern=r"nirs4all-matlab-octave-.*\.zip",
    )
    assert [url.rsplit("=", 1)[-1] for url in queries] == ["1", "2"]
    assert facts["published_version"] == "matlab-v0.11.3"
    assert facts["asset_downloads"] is None

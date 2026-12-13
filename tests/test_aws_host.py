"""scripts/aws_host.sh is CI's backend host (1b-v-2; P58-101's class): the AWS host's databases,
their URLs and the install step are read from ci.yml, so a CI change the host lacks fails here,
not three hours into a run (m2: the MySQL collation; 1b-v-2: `uv sync` without `--extra dev`)."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
HOST = (ROOT / "scripts" / "aws_host.sh").read_text()
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())


def _backend() -> dict:
    jobs = [j for j in CI["jobs"].values() if "mssql" in j.get("services", {})]
    assert len(jobs) == 1, "one CI job runs the four databases"
    return jobs[0]


def test_the_host_runs_cis_databases_on_cis_images_and_ports():
    services = _backend()["services"]
    assert len(services) == 4
    for name, svc in services.items():
        ports = svc["ports"][0]
        assert re.search(rf"-p {re.escape(ports)} {re.escape(svc['image'])}\s*$", HOST, re.M), \
            f"{name}: no `docker run ... -p {ports} {svc['image']}` in scripts/aws_host.sh"
        for key, value in svc.get("env", {}).items():
            if "${{" not in str(value):   # CI's per-run password: the host makes its own
                assert f"-e {key}={value} " in HOST, f"{name}: {key}={value}"


def test_the_host_exports_each_url_ci_sets_and_installs_as_ci_does():
    env = _backend()["env"]
    urls = {k for k in env if k.startswith("TEST_") and k.endswith("_URL")}
    assert len(urls) == 6
    for key in urls:
        assert re.search(rf"^export {key}=", HOST, re.M), key
        if "${{" not in env[key]:
            assert f"export {key}={env[key]}" in HOST, key
    installs = {s["run"] for s in _backend()["steps"] if s.get("run", "").startswith("uv sync")}
    assert installs == {"uv sync --frozen --extra dev"}
    assert all(f"\n{i}\n" in HOST for i in installs)

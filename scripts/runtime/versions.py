import os
import shlex
import stat
import subprocess
from pathlib import Path

workspace = Path(os.environ["GITHUB_WORKSPACE"])
report_path = workspace / "rpm-test-report" / "rpm-versions.txt"
expected_names = sorted(
    {
        line.split()[0]
        for line in (workspace / "repo/expected").read_text().splitlines()
    }
)
rpm_files = [workspace / "repo" / f"{name}.rpm" for name in expected_names]
binary_dirs = (
    "/bin/",
    "/sbin/",
    "/usr/bin/",
    "/usr/sbin/",
    "/usr/libexec/",
)

def rpm_query(rpm_file, query):
    result = subprocess.run(
        ["rpm", "-qp", "--qf", query, str(rpm_file)],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout

report = ["RPM and binary version report", "", "Installed RPMs:"]
binaries = {}
for rpm_file in rpm_files:
    package = rpm_query(
        rpm_file, "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}"
    ).strip()
    report.append(f"  {package}")
    file_entries = rpm_query(
        rpm_file, "[%{FILEMODES}\t%{FILENAMES}\n]"
    )
    for entry in file_entries.splitlines():
        mode, path = entry.split("\t", 1)
        if (
            path.startswith(binary_dirs)
            and (
                stat.S_ISREG(int(mode))
                or stat.S_ISLNK(int(mode))
            )
            and int(mode) & 0o111
        ):
            binaries.setdefault(path, set()).add(package)

version_args = {
    "/usr/bin/oc": ["version", "--client"],
    "/usr/bin/kubectl": ["version", "--client"],
    "/usr/bin/hyperkube": ["kubelet", "--version"],
}
failures = []
report.extend(["", "Executable binaries and full version output:"])
for binary, owners in sorted(binaries.items()):
    path = Path(binary)
    owners_text = ", ".join(sorted(owners))
    if not path.is_file() or not os.access(path, os.X_OK):
        failures.append(binary)
        report.extend(
            [
                "",
                f"$ {binary} (from {owners_text})",
                "NOT FOUND OR NOT EXECUTABLE",
            ]
        )
        continue

    args = [binary, *version_args.get(binary, ["--version"])]
    report.extend(["", f"$ {shlex.join(args)} (from {owners_text})"])
    try:
        result = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=30,
            check=False,
        )
        report.append(f"exit status: {result.returncode}")
        report.extend((result.stdout or "").rstrip().splitlines())
    except subprocess.TimeoutExpired as error:
        report.append("timed out after 30 seconds")
        output = error.stdout or ""
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        report.extend(output.rstrip().splitlines())
    except OSError as error:
        report.append(f"could not run version probe: {error}")

report_path.write_text("\n".join(report) + "\n")
print(report_path.read_text())
if not binaries:
    raise SystemExit("No executable files were found in the RPMs.")
if failures:
    raise SystemExit(
        "RPM binaries are missing or not executable: "
        + ", ".join(failures)
    )

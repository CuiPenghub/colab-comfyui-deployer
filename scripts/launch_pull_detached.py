"""在 Colab VM 上以脱离 Jupyter 内核的守护子进程安全启动 pull_models_fast.py。"""

import argparse
import os
import subprocess
import sys
import time


def is_pull_running(pid_file, script_basename):
    """检查 pid_file 对应的后台拉取进程是否仍在运行，防止重复启动。"""
    if not os.path.isfile(pid_file):
        return None
    try:
        pid = int(open(pid_file, encoding="utf-8").read().strip())
    except Exception:
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    cmdline_path = f"/proc/{pid}/cmdline"
    if os.path.exists(cmdline_path):
        try:
            cmdline = open(cmdline_path, "rb").read().replace(b"\x00", b" ").decode("utf-8", errors="replace")
            if script_basename not in cmdline:
                return None
        except OSError:
            pass
    return pid


def tail_text(path, max_lines=20):
    if not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.readlines()
    return "".join(lines[-max_lines:]).rstrip()


def main():
    parser = argparse.ArgumentParser(
        description="Launch pull_models_fast.py detached from the Jupyter kernel on Colab VM."
    )
    parser.add_argument("--pull-script", default=os.environ.get("PULL_SCRIPT", "/content/pull_models_fast.py"))
    parser.add_argument("--manifest", default=os.environ.get("MANIFEST_PATH", "/tmp/official_models_manifest.json"))
    parser.add_argument("--log-file", default=os.environ.get("PULL_LOG", "/content/pull_models.log"))
    parser.add_argument("--pid-file", default=os.environ.get("PULL_PID", "/content/pull_models.pid"))
    parser.add_argument("--backup-drive", action="store_true", default=os.environ.get("BACKUP_DRIVE") == "1")
    parser.add_argument("--hf-token-file", default=os.environ.get("HF_TOKEN_FILE", ""))
    parser.add_argument(
        "--concurrency",
        type=int,
        default=int(os.environ.get("PULL_CONCURRENCY", "3")),
    )
    parser.add_argument(
        "--aria2-conn",
        type=int,
        default=int(os.environ.get("ARIA2_CONN", "8")),
    )
    parser.add_argument("--force", action="store_true", default=os.environ.get("FORCE_PULL") == "1")
    args, _ = parser.parse_known_args()

    script_base = os.path.basename(args.pull_script)
    running_pid = is_pull_running(args.pid_file, script_base)
    if running_pid is not None:
        print(f"PULL_ALREADY_RUNNING PID={running_pid} LOG={args.log_file}", flush=True)
        tail = tail_text(args.log_file, 20)
        if tail:
            print(tail, flush=True)
        return

    if not os.path.isfile(args.pull_script):
        raise FileNotFoundError(
            f"Missing pull script at {args.pull_script}. Upload scripts/pull_models_fast.py first."
        )
    if not os.path.isfile(args.manifest):
        raise FileNotFoundError(
            f"Missing manifest at {args.manifest}. Run inspect_official_templates.py first."
        )

    cmd = [
        sys.executable,
        "-u",
        args.pull_script,
        "--manifest",
        args.manifest,
        "--concurrency",
        str(max(1, args.concurrency)),
        "--aria2-conn",
        str(max(1, args.aria2_conn)),
    ]
    if args.backup_drive:
        cmd.append("--backup-drive")
    if args.hf_token_file:
        cmd.extend(["--hf-token-file", args.hf_token_file])
    if args.force:
        cmd.append("--force")

    os.makedirs(os.path.dirname(os.path.abspath(args.log_file)), exist_ok=True)
    log_f = open(args.log_file, "w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd,
        cwd="/content" if os.path.isdir("/content") else None,
        stdin=subprocess.DEVNULL,
        stdout=log_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    os.makedirs(os.path.dirname(os.path.abspath(args.pid_file)), exist_ok=True)
    with open(args.pid_file, "w", encoding="utf-8") as pf:
        pf.write(str(proc.pid))

    time.sleep(3)
    rc = proc.poll()
    initial_log = tail_text(args.log_file, 40)

    if rc is not None:
        if rc != 0:
            print(f"PULL_FAILED_EARLY EXIT={rc}", flush=True)
            if initial_log:
                print(initial_log, flush=True)
            sys.exit(rc)
        print(f"PULL_FINISHED_IMMEDIATELY PID={proc.pid} LOG={args.log_file}", flush=True)
        if initial_log:
            print(initial_log, flush=True)
        return

    print(f"PULL_LAUNCHED_OK PID={proc.pid} LOG={args.log_file}", flush=True)
    if initial_log:
        print(initial_log, flush=True)


if __name__ == "__main__":
    main()

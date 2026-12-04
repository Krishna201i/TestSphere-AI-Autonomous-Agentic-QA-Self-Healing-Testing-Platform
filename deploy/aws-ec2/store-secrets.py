"""
Store the backend's secrets in SSM Parameter Store, encrypted, for the EC2 server.

    python deploy/aws-ec2/store-secrets.py                 # from the repository root
    python deploy/aws-ec2/store-secrets.py --env-file path/to/.env
    python deploy/aws-ec2/store-secrets.py --env-file render.env --all   # every setting in the file
    python deploy/aws-ec2/store-secrets.py --env-file render.env --only TOKEN_ENCRYPTION_KEY,LLM_TIMEOUT
    python deploy/aws-ec2/store-secrets.py --remove-retired   # delete the old Firebase settings from SSM

Reads the keys below from the .env file and writes each one as a SecureString
under /testsphere/.  With --all, every setting in the file is
stored except those the server sets itself (SERVER_SET) and hosting-specific
ones, e.g. to move a previous host's environment over.  Values are handed to
the AWS CLI in a temporary file, never on its command line, and are never
printed.  Run it again after changing a key; then rerun fetch-env.sh on the server.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

KEYS = ["DATABASE_URL", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "SUPABASE_SECRET_KEY", "TOKEN_ENCRYPTION_KEY",
        "LLM_PROVIDER", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL",
        # LLM_PROVIDER=chain: the fallback chain's order and each provider's key
        "LLM_CHAIN", "NVIDIA_API_KEY", "NVIDIA_KIMI_API_KEY", "NVIDIA_GEMMA_API_KEY", "NVIDIA_NEMOTRON_API_KEY",
        "GROQ_API_KEY",
        "GEMINI_API_KEY"]
# Set by docker-compose.yml (or meaningless on EC2): never copied with --all
SERVER_SET = {"APP_ENV", "PORT", "PIPELINE_EXECUTION", "ENGINE_MAX_BROWSERS", "CORS_ORIGINS", "DASHBOARD_URL",
              "LOG_FORMAT", "DATABASE_BACKEND", "LOCAL_DB_PATH", "ARTIFACTS_DIR", "PYTHON_VERSION", "NODE_VERSION",
              "VITE_API_URL", "BACKEND_HOST", "BACKEND_PORT", "DEBUG"}
# Settings of the Firebase era: --remove-retired deletes them from SSM once the
# server runs on Supabase (fetch-env.sh copies everything under /testsphere/)
RETIRED = ["FIREBASE_CREDENTIALS", "FIREBASE_WEB_API_KEY", "FIREBASE_AUTH_DOMAIN", "FIREBASE_PROJECT_ID"]
STANDARD_TIER_LIMIT = 4096
PROFILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,63}")
REGION_NAME = re.compile(r"[a-z]{2}(-gov)?-[a-z]+-[0-9]")
SETTING_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")


def read_env(path: Path) -> dict[str, str]:
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*([A-Z_][A-Z0-9_]*)\s*=\s*(.*)", line)
        if m:
            values[m.group(1)] = m.group(2).strip().strip('"').strip("'")
    return values


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--profile", default="testsphere")
    parser.add_argument("--region", default="ap-southeast-2")
    parser.add_argument("--all", action="store_true", help="store every setting in the file, not only KEYS")
    parser.add_argument("--only", default="", help="comma-separated names: store just these settings from the file")
    parser.add_argument("--remove-retired", action="store_true",
                        help=f"delete the Firebase-era settings ({', '.join(RETIRED)}) from SSM, and store nothing")
    args = parser.parse_args()

    # The AWS CLI reads the profile and Region from the environment, so neither
    # becomes a command argument; both must look like what they are.
    if not PROFILE_NAME.fullmatch(args.profile) or not REGION_NAME.fullmatch(args.region):
        parser.error("--profile must be a profile name and --region an AWS Region, e.g. ap-southeast-2")
    aws_env = {**os.environ, "AWS_PROFILE": args.profile, "AWS_REGION": args.region}

    # On PATH, else where the AWS CLI's Windows per-user installer puts it
    aws = shutil.which("aws") or str(Path.home() / "AppData/Local/Programs/Amazon/AWSCLIV2/aws.exe")
    if args.remove_retired:
        for key in RETIRED:
            result = subprocess.run(
                [aws, "ssm", "delete-parameter", "--name", f"/testsphere/{key}"],
                env=aws_env, capture_output=True, text=True, check=False)
            if result.returncode == 0:
                print(f"{key}: deleted")
            elif "ParameterNotFound" in result.stderr:
                print(f"{key}: not there")
            else:
                print(f"{key}: FAILED: {result.stderr.strip()[:300]}")
                return 1
        print("Now rerun fetch-env.sh on the server.")
        return 0
    env = read_env(Path(args.env_file))

    keys = KEYS
    if args.only:
        keys = [k.strip() for k in args.only.split(",") if k.strip()]
        bad = [k for k in keys if not SETTING_NAME.fullmatch(k)]
        if bad:
            parser.error(f"--only takes setting names like DATABASE_URL, not: {', '.join(bad)}")
    elif args.all:
        keys = [k for k in env if k not in SERVER_SET and not k.startswith("RENDER")]
        skipped = sorted(k for k in env if k not in keys)
        if skipped:
            print("not copied (set by the server or host-specific):", ", ".join(skipped))
    failed = 0
    for key in keys:
        value = env.get(key)
        if not value:
            print(f"{key}: not in {args.env_file}, skipped")
            continue
        fd, tmp = tempfile.mkstemp()
        try:
            os.write(fd, value.encode("utf-8"))
            os.close(fd)
            result = subprocess.run(
                [aws, "ssm", "put-parameter",  # nosemgrep: dangerous-subprocess-use-tainted-env-args - an argument list (no shell); names are checked setting names, the value goes in a file
                 "--name", f"/testsphere/{key}", "--type", "SecureString", "--overwrite",
                 "--tier", "Advanced" if len(value) > STANDARD_TIER_LIMIT else "Standard",
                 "--value", f"file://{tmp}", "--query", "Version", "--output", "text"],
                env=aws_env, capture_output=True, text=True, check=False)
        finally:
            os.remove(tmp)
        if result.returncode == 0:
            print(f"{key}: stored (version {result.stdout.strip()})")
        else:
            failed += 1
            print(f"{key}: FAILED: {result.stderr.strip()[:300]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

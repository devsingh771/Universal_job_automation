#!/usr/bin/env python3
"""
open_job.py - Opens tracked jobs from job_tracker.csv in Google Chrome (cross-platform).

Usage:
    python scripts/open_job.py 1
    python scripts/open_job.py --id LIN-15
    python scripts/open_job.py --all
    python scripts/open_job.py --list
    python scripts/open_job.py 1 --profile "Profile 1"
"""

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from scripts.config_loader import TRACKER_PATH, load_pipeline_config


def detect_chrome_binary():
    if sys.platform.startswith("win"):
        candidates = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        for c in candidates:
            if os.path.exists(c):
                return c
    elif sys.platform == "darwin":
        mac_path = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.path.exists(mac_path):
            return mac_path
    else:
        for cmd in ("google-chrome", "chromium", "chromium-browser"):
            found = shutil.which(cmd)
            if found:
                return found
    return None


def load_jobs():
    if not TRACKER_PATH.exists():
        print(f"[!] {TRACKER_PATH.name} not found.")
        return []
    with open(TRACKER_PATH, "r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def format_url_for_member(url, platform):
    url = url.strip()
    if platform.lower() == "linkedin":
        m = re.search(r"(\d{9,})", url)
        if m:
            return f"https://www.linkedin.com/jobs/search/?currentJobId={m.group(1)}"
    return url


def open_in_chrome(url, profile_name="Default"):
    chrome_bin = detect_chrome_binary()
    if not chrome_bin:
        webbrowser.open(url)
        return
    cmd = [chrome_bin, f"--profile-directory={profile_name}", url]
    subprocess.Popen(cmd)


def main():
    cfg = load_pipeline_config()
    default_profile = cfg.get("pipeline", {}).get("chrome_profile", "Default")

    parser = argparse.ArgumentParser(description="Open job applications in your logged-in Chrome profile.")
    parser.add_argument("index", nargs="?", type=int, help="Job index number from --list (1, 2, ...)")
    parser.add_argument("--id", type=str, help="Job ID from job_tracker.csv")
    parser.add_argument("--all", action="store_true", help="Open all 'Ready to Apply' jobs in Chrome tabs")
    parser.add_argument("--profile", type=str, default=default_profile, help="Chrome profile directory")
    parser.add_argument("--list", action="store_true", help="List all jobs with their index numbers")

    args = parser.parse_args()
    jobs = load_jobs()

    if not jobs:
        print("[!] No jobs found in tracker.")
        return

    if args.list:
        print("\n" + "=" * 75)
        print(" Tracked Jobs:")
        print("=" * 75)
        for idx, j in enumerate(jobs, 1):
            print(f"[{idx:2d}] {j.get('Platform', ''):<9} | {j.get('Company', ''):<22} | {j.get('Role', '')[:25]} | {j.get('Status', '')}")
        print("=" * 75)
        return

    if args.all:
        targets = [j for j in jobs if "Ready" in (j.get("Status") or "")]
    elif args.id:
        targets = [j for j in jobs if j.get("Job ID") == args.id]
    elif args.index is not None:
        if 1 <= args.index <= len(jobs):
            targets = [jobs[args.index - 1]]
        else:
            print(f"[!] Invalid index {args.index}. Available: 1 to {len(jobs)}")
            return
    else:
        targets = [jobs[0]]

    if not targets:
        print("[!] No matching jobs found to open.")
        return

    print(f"[*] Opening {len(targets)} job(s) in Chrome (profile: {args.profile})...")
    for idx, j in enumerate(targets, 1):
        raw_url = j.get("Job URL") or j.get("URL") or ""
        if not raw_url:
            continue
        url = format_url_for_member(raw_url, j.get("Platform", ""))
        print(f"  [{idx}/{len(targets)}] {j.get('Company', '')} - {j.get('Role', '')}: {url}")
        open_in_chrome(url, profile_name=args.profile)
        if idx % 10 == 0 and idx < len(targets):
            time.sleep(2)


if __name__ == "__main__":
    main()

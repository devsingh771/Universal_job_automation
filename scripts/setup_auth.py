#!/usr/bin/env python3
"""
setup_auth.py - Interactive one-time authentication session manager.
Saves authenticated browser state for Instahyre, LinkedIn, Naukri, Indeed,
and Gmail OAuth2 so searches and applications can run smoothly.
"""

import argparse
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

SESSIONS_DIR = BASE_DIR / ".sessions"

PLATFORMS = {
    "instahyre": {
        "name": "Instahyre",
        "url": "https://www.instahyre.com/login/",
        "session_file": SESSIONS_DIR / "instahyre_state.json",
        "success_indicators": ["/candidate/", "/dashboard", "/opportunities", "instahyre.com/candidate"],
    },
    "linkedin": {
        "name": "LinkedIn",
        "url": "https://www.linkedin.com/login",
        "session_file": SESSIONS_DIR / "linkedin_state.json",
        "success_indicators": ["linkedin.com/feed", "linkedin.com/in/", "linkedin.com/jobs"],
    },
    "naukri": {
        "name": "Naukri",
        "url": "https://www.naukri.com/nlogin/login",
        "session_file": SESSIONS_DIR / "naukri_state.json",
        "success_indicators": ["naukri.com/mnjuser/profile", "naukri.com/mnjuser/homepage"],
    },
    "indeed": {
        "name": "Indeed India",
        "url": "https://secure.indeed.com/auth?continue=https%3A%2F%2Fin.indeed.com%2F",
        "session_file": SESSIONS_DIR / "indeed_state.json",
        "success_indicators": ["indeed.com", "myjobs"],
    },
    "gmail": {
        "name": "Gmail REST API",
        "url": "https://accounts.google.com/o/oauth2/auth",
        "session_file": BASE_DIR / "token.json",
        "success_indicators": ["token.json"],
    },
}


def check_playwright():
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright
    except ImportError:
        print("\n[!] Playwright is not installed.")
        print("To install dependencies, run:")
        print("    pip install -r requirements.txt && python -m playwright install chromium\n")
        sys.exit(1)


def authenticate_platform(platform_key):
    import time
    config = PLATFORMS[platform_key]
    sync_playwright = check_playwright()

    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    print(f"\n{'='*60}")
    print(f"Launching browser to authenticate on {config['name']}...")
    print(f"URL: {config['url']}")
    print(f"{'='*60}")
    print("Please log in using your credentials, Google, or OTP in the opened window.")
    print("Once logged in and you see your feed/dashboard, return here and press [ENTER]...\n")

    with sync_playwright() as p:
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-infobars",
        ]
        try:
            browser = p.chromium.launch(
                channel="chrome",
                headless=False,
                args=launch_args,
            )
        except Exception:
            browser = p.chromium.launch(
                headless=False,
                args=launch_args,
            )
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
            viewport={"width": 1280, "height": 800},
        )

        context.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            });
            window.chrome = {
                runtime: {}
            };
            Object.defineProperty(navigator, 'plugins', {
                get: () => [1, 2, 3, 4, 5]
            });
            Object.defineProperty(navigator, 'languages', {
                get: () => ['en-US', 'en']
            });
        """)

        page = context.new_page()
        page.goto(config["url"], wait_until="domcontentloaded")

        try:
            input("\n>>> Press [ENTER] in this terminal once you have logged into your account: ")
        except EOFError:
            print("\n[*] Waiting 60 seconds for login...")
            time.sleep(60)

        context.storage_state(path=str(config["session_file"]))
        print(f"\n[+] Successfully captured authenticated session for {config['name']}!")
        print(f"    Saved to: {config['session_file']}\n")
        browser.close()


def print_status():
    print(f"\n{'='*50}")
    print(" Authentication Sessions Status")
    print(f"{'='*50}")
    for key, cfg in PLATFORMS.items():
        if cfg["session_file"].exists():
            size = cfg["session_file"].stat().st_size
            print(f"  [+] {cfg['name']:<14} : Authenticated ({size} bytes)")
        else:
            print(f"  [x] {cfg['name']:<14} : Not setup (Run: python scripts/setup_auth.py --platform {key})")
    print(f"{'='*50}\n")


def authenticate_gmail():
    from scripts.gmail_client import get_gmail_service
    print("\n[*] Starting Gmail OAuth 2.0 flow...")
    svc = get_gmail_service(interactive=True)
    if svc:
        profile = svc.users().getProfile(userId="me").execute()
        print(f"\n[+] Successfully connected to Gmail: {profile.get('emailAddress')}")


def main():
    parser = argparse.ArgumentParser(description="Authenticate job platform sessions for automated applications.")
    parser.add_argument(
        "--platform",
        choices=["all", "instahyre", "linkedin", "naukri", "indeed", "gmail", "status"],
        default="status",
        help="Target platform to authenticate or check status",
    )
    args = parser.parse_args()

    if args.platform == "status":
        print_status()
    elif args.platform == "gmail":
        authenticate_gmail()
        print_status()
    elif args.platform == "all":
        for p in ["linkedin", "naukri", "instahyre", "indeed"]:
            authenticate_platform(p)
        authenticate_gmail()
        print_status()
    else:
        authenticate_platform(args.platform)
        print_status()


if __name__ == "__main__":
    main()

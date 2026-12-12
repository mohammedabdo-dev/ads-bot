#!/usr/bin/env python3
"""Download the Arabic fonts at build time (keeps the repo free of binaries)."""
import os
import urllib.request

BASE = "https://cdn.jsdelivr.net/gh/google/fonts@main/ofl"
FONTS = {
    "Cairo-var.ttf": f"{BASE}/cairo/Cairo%5Bslnt%2Cwght%5D.ttf",
    "Tajawal-Bold.ttf": f"{BASE}/tajawal/Tajawal-Bold.ttf",
    "Tajawal-Regular.ttf": f"{BASE}/tajawal/Tajawal-Regular.ttf",
}

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    for name, url in FONTS.items():
        path = os.path.join(here, name)
        if os.path.exists(path) and os.path.getsize(path) > 10000:
            continue
        print("fetching", name)
        urllib.request.urlretrieve(url, path)
        print(" ->", os.path.getsize(path), "bytes")

if __name__ == "__main__":
    main()

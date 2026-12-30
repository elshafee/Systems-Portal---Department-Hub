"""Writes one row in every Supabase database, so that none is paused for inactivity. Run by GitHub Actions."""

import os
import sys

from dotenv import load_dotenv
from services.database import ping

DATABASES = ("SUPABASE_DB_URL", "SUPABASE_DB_URL_ESSIC", "SUPABASE_DB_URL_VICE_DEAN", "SUPABASE_DB_URL_AIE")


def main():
    load_dotenv()
    failed, seen = 0, set()
    for name in DATABASES:
        url = os.environ.get(name)
        if not url or url in seen:
            continue
        seen.add(url)
        try:
            ping(url, timeout=15)
            print(f"{name}: written")
        except Exception as e:
            failed += 1
            print(f"{name}: failed ({type(e).__name__})")
    return 1 if failed or not seen else 0


if __name__ == "__main__":
    sys.exit(main())

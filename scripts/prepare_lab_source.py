"""Generate a proposed manifest from an explicitly trusted repository. Never enables it."""

import argparse
import json

from fairy.lab_course import FORMATS
from fairy.lab_supply import discover


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("repository")
    p.add_argument("bundle")
    p.add_argument("formats", nargs="+", choices=FORMATS)
    args = p.parse_args()
    print(
        json.dumps(
            {
                args.bundle: dict(
                    repo=args.repository,
                    types=args.formats,
                    **discover(args.repository),
                )
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()

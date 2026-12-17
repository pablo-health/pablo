# Copyright (c) 2026 Pablo Health, LLC. Licensed under AGPL-3.0.

"""Hold, release or show one practice's hold, from the operator's shell.

    practice_hold.py hold <practice_id> --by <operator> --reason <why>
        [--message <text>] [--later-message <text> --later-after-business-days <n>]
        [--self-service]
    practice_hold.py release <practice_id> --by <operator> --reason <why>
    practice_hold.py show <practice_id>

Each hold and release writes a platform audit row in the same transaction.
Run after ``migrate.py``.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Hold or release one practice.")
    commands = parser.add_subparsers(dest="command", required=True)
    hold = commands.add_parser("hold", help="hold a practice")
    hold.add_argument("practice_id")
    hold.add_argument("--by", required=True, help="who is placing the hold")
    hold.add_argument("--reason", required=True)
    hold.add_argument(
        "--message", help="what its members see; the deployment's default if left out"
    )
    hold.add_argument("--later-message", help="what they see once the business days have passed")
    hold.add_argument("--later-after-business-days", type=int)
    hold.add_argument(
        "--self-service",
        action="store_true",
        help="its members may release it through the deployment's verifier",
    )
    release = commands.add_parser("release", help="release a practice's hold")
    release.add_argument("practice_id")
    release.add_argument("--by", required=True, help="who is releasing it")
    release.add_argument("--reason", required=True)
    show = commands.add_parser("show", help="show a practice's active hold")
    show.add_argument("practice_id")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)

    # Imported here: run as a script, backend/ is on the path only once __main__ has put it there.
    from app.db import create_standalone_session  # noqa: PLC0415
    from app.practice_hold import (  # noqa: PLC0415
        PracticeHold,
        PracticeHoldError,
        active_hold,
        place_hold,
        release_hold,
    )
    from app.repositories.postgres.platform_audit import (  # noqa: PLC0415
        PostgresPlatformAuditRepository,
    )
    from app.services.platform_audit_service import PlatformAuditService  # noqa: PLC0415

    with create_standalone_session() as session:
        audit = PlatformAuditService(PostgresPlatformAuditRepository(session))
        hold: PracticeHold | None
        try:
            if args.command == "hold":
                hold = place_hold(
                    session,
                    args.practice_id,
                    reason=args.reason,
                    by=args.by,
                    audit=audit,
                    message=args.message,
                    later_message=args.later_message,
                    later_after_business_days=args.later_after_business_days,
                    self_service=args.self_service,
                )
            elif args.command == "release":
                hold = release_hold(
                    session, args.practice_id, reason=args.reason, by=args.by, audit=audit
                )
            else:
                hold = active_hold(session, args.practice_id)
        except PracticeHoldError as exc:
            print(exc, file=sys.stderr)
            return 1
        session.commit()

    if args.command == "release":
        print(f"Released practice {args.practice_id}.")
    elif hold is None:
        print(f"Practice {args.practice_id} is not on hold.")
    else:
        print(f"Practice {hold.practice_id} on hold since {hold.held_at.isoformat()}.")
        print(f"Reason: {hold.reason}")
        print(f"Members see: {hold.current_message()}")
    return 0


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent.parent)
    sys.path.insert(0, str(Path.cwd()))
    sys.exit(main())

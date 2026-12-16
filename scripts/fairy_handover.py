"""V19 host change. Connect both hosts to the same authoritative PostgreSQL database."""
import argparse
from getpass import getpass
import json
import os

from fairy import handover, embodiment
from fairy.store import Store

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choices = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "here", "accept", "abort"):
        choices.add_parser(name)
    plan = choices.add_parser("prepare")
    plan.add_argument("--target",required=True)
    plan.add_argument("--epoch",type=int,required=True)
    args=parser.parse_args()
    if args.command=="here":
        return print(embodiment.host_id() or "unavailable")
    db=Store(os.environ["FAIRY_DATABASE_URL"])
    if args.command=="prepare":
        result=handover.prepare(db,args.target,args.epoch)
    elif args.command=="status":
        result=handover.status(db)
    else:
        op = handover.accept if args.command=="accept" else handover.abort
        result=op(db,getpass("请输入本次交接码 "))
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()

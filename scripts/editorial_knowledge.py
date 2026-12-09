#!/usr/bin/env python3
"""EKB-6 offline operator CLI. Never calls a model or runs the newsroom."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from modules.editorial_knowledge_store import Store, store_path
from modules.editorial_knowledge_ingest import ingest
from modules import editorial_knowledge_lifecycle as life


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--store',type=Path,default=store_path())
    commands=parser.add_subparsers(dest='command',required=True)
    p=commands.add_parser('ingest');p.add_argument('--source',type=Path,required=True);p.add_argument('--max-files',type=int,default=128)
    for name in ['verify','recover','inspect']:commands.add_parser(name)
    p=commands.add_parser('propose');p.add_argument('--input',type=Path,required=True)
    p=commands.add_parser('review');p.add_argument('--proposal',required=True);p.add_argument('--record-hash',required=True);p.add_argument('--input',type=Path,required=True)
    p=commands.add_parser('promote');p.add_argument('--proposal',required=True);p.add_argument('--record-hash',required=True);p.add_argument('--review-hash',required=True);p.add_argument('--authority-ref',required=True)
    p=commands.add_parser('register-release');p.add_argument('--input',type=Path,required=True);p.add_argument('--expected-hash',required=True);p.add_argument('--authority-ref',required=True)
    for name in ['revoke','restore']:
        p=commands.add_parser(name);p.add_argument('--release-hash',required=True);p.add_argument('--target',required=True);p.add_argument('--authority-ref',required=True);p.add_argument('--reason',required=True)
    args=parser.parse_args(argv)
    if args.command=='ingest':
        if not 1<=args.max_files<=128:parser.error('max-files must be 1..128')
        result=ingest(args.source,args.store,max_files=args.max_files)
    else:
        with Store(args.store).locked() as store:
            if args.command in {'verify','inspect'}:
                result={'status':'verified','sequence':store.state['sequence'],'journal_sha256':store.state['tail_sha256'],
                        'observations':len(store.state['observations']),'sources':len(store.state['sources']),
                        'proposals':store.state['proposals'] if args.command=='inspect' else len(store.state['proposals']),
                        'registered_releases':list(store.state['releases']),'revoked':list(store.state['revoked']),
                        'control_update_pending':(store.root/'controls.pending').exists()}
            elif args.command=='recover':result=life.recover(store)
            elif args.command=='propose':result=life.propose(store,json.loads(args.input.read_text()))
            elif args.command=='review':result=life.review(store,args.proposal,args.record_hash,json.loads(args.input.read_text()))
            elif args.command=='promote':result=life.promote(store,args.proposal,args.record_hash,args.review_hash,args.authority_ref)
            elif args.command=='register-release':
                raw=args.input.read_bytes();result=life.register_release(store,json.loads(raw),hashlib.sha256(raw).hexdigest(),args.expected_hash,args.authority_ref)
            else:result=life.revoke_or_restore(store,args.release_hash,args.target,args.authority_ref,args.reason,restore=args.command=='restore')
    print(json.dumps(result,ensure_ascii=False,sort_keys=True));return 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,KeyError,OSError) as exc:
        print(json.dumps({'status':'error','reason':type(exc).__name__,'detail':str(exc)}),file=sys.stderr);raise SystemExit(2)

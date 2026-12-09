"""Read-only adapters for existing publication reviews. All output is unvalidated EKB evidence."""
from __future__ import annotations
import hashlib
import json
import os
import re
from pathlib import Path
from modules.editorial_knowledge_store import Store, digest, store_path

ADAPTER_VERSION = 'ekb-review-adapter-v1'
MAX_FILE = 8 * 1024 * 1024
MAX_FILES = 10000
MAX_BATCH = 128
SUFFIXES = ('.audit.json', '.duplicate-audit.json', '.title.review.json')


def post_id(value):
    if isinstance(value, bool): return None
    if isinstance(value, int) and value > 0: return value
    if isinstance(value, str) and value.isdecimal() and int(value) > 0: return int(value)
    return None


def scalar(row, keys):
    return next((row[k] for k in keys if isinstance(row.get(k), str)), None)


def candidate_hints(category):
    # Retrieval suggestions only, derived from existing human-authored taxonomy.
    # They do not assert the historical edit is correct or validate a lesson.
    mapping=[(r'gramm|articol|accord','EKB-B-0004'),(r'cert|uncertain|negat','EKB-B-0001'),
             (r'refer|actor|soggett','EKB-B-0003'),(r'action|position|direzion|movement','EKB-B-0002'),
             (r'idiom|calc','EKB-B-0005'),(r'chronolog|tempor','EKB-B-0006'),
             (r'terminolog|wrestling','EKB-B-0007'),(r'quot|citaz','EKB-A-0003'),
             (r'quant|unit|numer','EKB-B-0009')]
    return [ident for pattern,ident in mapping if re.search(pattern,category,re.I)]


def normalize(data, path):
    if not isinstance(data, dict): return [], [{'pointer': '', 'reason': 'non_object'}]
    result = []; rejected = []
    rootpost = post_id(data.get('post_id'))
    claims = {k: data[k] for k in ['status', 'outcome', 'save_status', 'verification_status',
              'verified_exact_content', 'after_actual_sha256', 'after_expected_sha256',
              'before_sha256', 'content_sha256', 'source_identity_verified', 'save_succeeded', 'verification_passed',
              'authenticated_status_draft', 'public_absence_verified', 'authenticated_verified', 'public_verified', 'verified'] if k in data}
    def add(kind, identity, detail, pointer):
        result.append({'observation_id': 'EKB-O-' + digest(identity), 'kind': kind, 'identity': identity,
                       'detail': detail, 'pointer': pointer, 'feedback_claims': claims,
                       'semantic_validation': 'unreviewed', 'runtime_authority': False})
    root_change = scalar(data,['before','old','from','original']) is not None and scalar(data,['after','new','to','replacement','corrected','after_expected']) is not None
    for key in ['corrections', 'changes', 'edits'] + ([''] if root_change else []):
        values = [data] if key == '' else data.get(key, [])
        if not isinstance(values, list): rejected.append({'pointer': '/' + key, 'reason': 'non_list_changes'}); continue
        for i, change in enumerate(values):
            ptr = '/' + key + '/' + str(i) if key else ''
            if isinstance(change, list) and len(change) >= 3 and change[0] in {'content','title','excerpt','body','body_html'}:
                change = {'field': change[0], 'before': change[1], 'after': change[2]}
            if not isinstance(change, dict): rejected.append({'pointer': ptr, 'reason': 'non_object_change'}); continue
            old = scalar(change, ['before','old','from','original']); new = scalar(change, ['after','new','to','replacement','corrected','after_expected'])
            ident = post_id(change.get('post_id')) or rootpost
            field = change.get('field') or ('title' if '.title.' in path else 'content')
            if field in {'body','body_html'}: field = 'content'
            if (not ident or not isinstance(field,str) or field not in {'content','title','excerpt'} or old is None or new is None
                    or old == new or max(len(old),len(new)) > 16384):
                rejected.append({'pointer': ptr, 'reason': 'missing_identity_or_unsupported_change', 'record_sha256': digest(change)}); continue
            identity = {'post_id': ident, 'field': field, 'before': old, 'after': new}
            excerpt = scalar(change, ['source_excerpt','source_passage','source_quote','source','evidence'])
            add('correction', identity, {'category_hint': change.get('category'), 'reason': str(change.get('reason') or '')[:1000],
                'source_excerpt': excerpt[:1000] if excerpt else None, 'excerpt_truncated': bool(excerpt and len(excerpt)>1000),
                'after_field_role': 'intended' if 'after_expected' in change and not any(k in change for k in ['after','new','to','replacement','corrected']) else 'reported_replacement',
                'source_url': change.get('source_url') or data.get('source_url'),
                'lesson_candidate_hints': candidate_hints(str(change.get('category') or ''))}, ptr)
    pair_rows = []
    def walk_pairs(value, pointer='', parent_post=None, depth=0):
        if depth>64: raise ValueError('schema_depth_limit')
        if isinstance(value,dict):
            target=post_id(value.get('post_id')) or parent_post
            left=next((post_id(value.get(k)) for k in ['first_id','anchor_id','anchor_post_id','prior_post_id'] if post_id(value.get(k))),None)
            right=post_id(value.get('second_id')) or target
            if left and right and left!=right and any(k in value for k in ['outcome','decision','reason']):
                pair_rows.append((pointer,value,left,right))
            for k,child in value.items():walk_pairs(child,pointer+'/'+str(k),target,depth+1)
        elif isinstance(value,list):
            for i,child in enumerate(value):
                ptr=pointer+'/'+str(i)
                if isinstance(child,list) and len(child)>=3 and post_id(child[0]) and isinstance(child[1],str) and parent_post:
                    walk_pairs({'anchor_id':child[0],'post_id':parent_post,'outcome':child[1],'reason':child[2]},ptr,parent_post,depth+1)
                else:walk_pairs(child,ptr,parent_post,depth+1)
    walk_pairs(data)
    for ptr,row,left,right in pair_rows:
        def version(names):
            return next((row[k] for k in names if isinstance(row.get(k),dict) and any('sha256' in str(x) for x in row[k])),None)
        first=version(['first_version','anchor_versions','anchor_version','prior_version','anchor_hashes'])
        second=version(['second_version','versions','before_correction_versions','before_hashes','original_hashes'])
        identity={'first_post_id':left,'second_post_id':right,'first_version':first,'second_version':second,
                  'claimed_outcome':row.get('outcome') or row.get('decision') or row.get('status')}
        add('pair_feedback',identity,{'reason':str(row.get('reason') or '')[:2000],
            'endpoint_version_hashes_supplied':bool(first and second)},ptr)
    if isinstance(data.get('cases'),list):
        for i,row in enumerate(data['cases']):
            if isinstance(row,dict) and rootpost:
                add('review_case',{'post_id':rootpost,'case':row}, {'claimed_status':row.get('status')},'/cases/'+str(i))
            else: rejected.append({'pointer':'/cases/'+str(i),'reason':'uninterpretable_case'})
    if not result and rootpost and post_id(data.get('anchor_id')) and 'authenticated_status_draft' in data:
        add('withdrawal_feedback',{'post_id':rootpost,'anchor_post_id':post_id(data['anchor_id']),
            'authenticated_status_draft':data['authenticated_status_draft']},
            {'no_duplicate_or_false_negative_inferred':True},'')
    if not result and rootpost and any(k in data for k in ['status','outcome','decision','title_reviewed','verification_passed','verified']):
        add('review_screening', {'post_id':rootpost,'outcome':data.get('outcome') or data.get('status') or data.get('decision'),
            'content_sha256':data.get('content_sha256'),'title_sha256':data.get('title_sha256'),
            'original_hashes':data.get('original_hashes'),'result_hashes':data.get('result_hashes')},
            {'reason':str(data.get('reason') or '')[:2000], 'no_true_negative_inferred':True},'')
    if not result and not rejected: rejected.append({'pointer':'','reason':'unsupported_schema'})
    if len(result)>1000: raise ValueError('observation_limit')
    return result,rejected


def ingest(source_root, output_root, *, max_files=MAX_BATCH):
    source=Path(source_root); output=Path(output_root)
    if type(max_files) is not int or not 1<=max_files<=MAX_BATCH:raise ValueError('invalid_batch_limit')
    if not source.is_dir() or source.is_symlink(): return {'status':'unavailable','reason':'source_unavailable','observations':None}
    if source.resolve()==output.resolve() or source.resolve().is_relative_to(output.resolve()) or output.resolve().is_relative_to(source.resolve()):
        raise ValueError('source_store_overlap')
    paths=sorted(p for p in source.rglob('*.json') if p.name.endswith(SUFFIXES))
    if len(paths)>MAX_FILES: raise ValueError('source_file_limit')
    changed=0;remaining=0;unstable=[]
    with Store(output).locked() as store:
        old_count=len(store.state['observations']);old_sequence=store.state['sequence']
        for path in paths:
            relative=path.relative_to(source).as_posix()
            try:
                if path.is_symlink() or not path.resolve().is_relative_to(source.resolve()): raise ValueError('source_path_escape')
                initial=path.stat()
                if initial.st_size>MAX_FILE: raise ValueError('source_size_limit')
                with path.open('rb') as f: raw=f.read(MAX_FILE+1)
                final=path.stat()
                if len(raw)>MAX_FILE or (initial.st_size,initial.st_mtime_ns,initial.st_ino)!=(final.st_size,final.st_mtime_ns,final.st_ino):
                    raise ValueError('source_changed_during_read')
                sha=hashlib.sha256(raw).hexdigest()
            except Exception as exc:
                unstable.append({'path':relative,'reason':str(exc) if isinstance(exc,ValueError) else type(exc).__name__});continue
            previous=store.state['sources'].get(relative)
            if previous and previous['sha256']==sha and previous.get('adapter_version')==ADAPTER_VERSION: continue
            if changed>=max_files: remaining+=1;continue
            ref={'path':relative,'source_root':str(source.resolve()),'sha256':sha,'size_bytes':len(raw),'adapter_version':ADAPTER_VERSION}
            try:
                data=json.loads(raw);observations,rejected=normalize(data,relative)
                kind='source_ingested' if observations else 'source_rejected'
                payload={'source':ref,'observations':observations,'uninterpreted':rejected}
            except Exception as exc:
                kind='source_rejected';payload={'source':ref,'observations':[],'reason':type(exc).__name__}
            store.append(kind,payload);changed+=1
        if store.state['sequence']!=old_sequence:store.checkpoint()
        missing=sorted(set(store.state['sources'])-{p.relative_to(source).as_posix() for p in paths})
        return {'status':'partial' if remaining or unstable else 'complete','files_censused':len(paths),'files_processed':changed,
                'files_remaining':remaining,'unstable_sources':unstable,'missing_previous_sources':missing,
                'new_observations':len(store.state['observations'])-old_count,'observations':len(store.state['observations']),
                'sources_total':len(store.state['sources']),'sequence':store.state['sequence'],'journal_sha256':store.state['tail_sha256'],
                'unvalidated_observations':len(store.state['observations'])}


def ingest_safe():
    if os.getenv('OWTV_EKB_INGEST_ENABLED','').lower() not in {'1','true','yes'}:return {'status':'disabled'}
    try:
        return ingest(os.getenv('OWTV_EKB_REVIEW_ROOT','/home/opc/owtv-publication-review'),store_path())
    except BlockingIOError:return {'status':'busy','observations':None}
    except Exception as exc:return {'status':'unavailable','reason':type(exc).__name__,'observations':None}

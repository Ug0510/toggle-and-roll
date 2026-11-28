"""Backend controller. Run on the evaluation backend; stdin/stdout serve the model gateway."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import argparse
import hashlib
import json
import os
import secrets
import sys

from .visible import projection, payload, reason_options
from real_simulater_testing.kaggle.privacy import PrivacyProjection
from real_simulater_testing.kaggle.profiles import PROFILES
from real_simulater_testing.kaggle.pilot import paired_identities, safe_ticket

ROOT = Path(__file__).resolve().parents[2]
SETUP = Path(os.environ.get('TOGGLE_ROLL_PILOT_SETUP') or Path(__file__).with_name('protocol.json'))
P = json.loads(SETUP.read_bytes())
sys.path.insert(0, str(ROOT/'layer4'))
import native
import provision_native as provision
from drill import Drill, Store, PILOT_COHORTS, load_protocol, token_digest
from fixtures import FixtureService
from ship_or_hold import handler, catalog


def wire(event, **kwargs):
    print(json.dumps({'event': event, **kwargs}, allow_nan=False), flush=True)


def save(root, name, data):
    p = root/name
    draft = p.with_suffix('.part')
    draft.write_text(json.dumps(data, allow_nan=False, indent=2)+'\n')
    draft.replace(p)


def setup(directory, binary):
    key = os.environ[native.ADMIN_KEY_ENV]
    cohort = P['cohort'] + '_' + secrets.token_hex(5)
    name = 'ship_or_hold_' + cohort
    native.COHORT_FLAGS[cohort] = name
    provision.PRIVATE = directory
    provision.CONFIG[cohort] = 'native'
    provision.HYPOTHESES[cohort] = 'Model-controlled interface pilot only. ' + P['business_question']
    env = dict(os.environ, FLAGSMITH_NO_INPUT='1', FLAGSMITH_ORGANISATION=str(provision.ORGANISATION))
    args = SimpleNamespace(origin=native.ORIGIN, project=native.PROJECT_ID, flagsmith_bin=binary)
    i = provision.BootstrapInstance(args, env, key)
    staging, prod = provision.scope(i)
    prefix = f"/api/v1/environments/{staging['api_key']}/"
    warehouse = i.request(prefix+'warehouse-connections/')
    assert len(warehouse)==1 and warehouse[0]['status']=='connected' and warehouse[0]['warehouse_type']=='postgres'
    assert warehouse[0]['config']['source']=='flagsmith_database'
    metric = i.named(prefix+'experiment-metrics/',native.CONVERSION)
    assert metric and all(metric.get(k)==v for k,v in provision.METRIC.items())
    assert i.named(prefix+'experiments/',name) is None and provision.disabled(i.flag(prod,name))
    provision.provision_experiment(i,staging,prefix,cohort,metric['id'],start=True)
    assert provision.disabled(i.flag(prod,name))
    engine = native.NativeExperiment.from_file(directory/'native/native.json')
    PILOT_COHORTS.add(cohort)
    return engine


def balanced_identities(native_exp, run_id, sessions):
    """Pre-screen fresh transient identities until each native arm has the planned number of participants."""
    need = {arm: sum(1 for planned, _ in sessions if planned == arm) for arm in ('manual', 'assisted')}
    selected = {'manual': [], 'assisted': []}
    for _ in range(max(64, 8 * sum(need.values()))):
        identity = f"ship-or-hold-v3-{run_id}-{secrets.token_hex(12)}"
        arm = native_exp.assignment(identity)
        if len(selected[arm]) < need[arm]:
            selected[arm].append(identity)
        if all(len(selected[arm]) == need[arm] for arm in need):
            return selected
    raise RuntimeError('Could not enroll the planned native arms without opening a participant.')


def call_http(base, endpoint, token, body=None):
    headers={'Authorization':'Bearer '+token,'Accept':'application/json'}
    if body is not None:
        headers['Content-Type']='application/json'
    req = Request(base+'/api/'+endpoint, headers=headers,
                  data=None if body is None else json.dumps(body).encode())
    # Match the released browser's bounded recovery for service errors. Dispatch an action once.
    for attempt in range(3 if body is None else 1):
        try:
            with urlopen(req, timeout=240) as res:
                return json.load(res)
        except HTTPError as error:
            if body is not None or error.code not in (502, 503, 504) or attempt == 2:
                raise
            error.close()
            sleep(1)


def session(root, number, profile, token, base, drill):
    sid = 'S%02d'%number
    private = drill.store.get(token_digest(token))
    known = [name for t in private['tickets'] for name in
             (t['fixture']['feature'],*(r['name'] for r in t['fixture']['evidence']['overrides']))]
    privacy = PrivacyProjection(fixture_names=known,private_strings=(token,))
    reasons = reason_options(ROOT)
    counts={'model_calls':0,'ui_submissions':0,'invalid_selections':0,'input_tokens':0,
            'cached_input_tokens':0,'output_tokens':0,'reasoning_output_tokens':0}
    actor_seconds=0
    blocked_seconds=0
    prior=[]
    began=monotonic()
    wall_start=datetime.now(timezone.utc).isoformat(timespec='seconds')
    reasons_for_stop=''
    view=call_http(base,'session',token)
    wire('opened',session=sid,arm=view['arm'])
    with (root/(sid+'.jsonl')).open('x',encoding='utf-8') as trace:
        while view['status']=='open' and view['seconds_remaining']>0:
            page=projection(view,privacy,reasons)
            available=any(t.get('actions') for t in page['tickets'])
            if not available:
                if any(t['applying'] or t.get('rechecking') for t in view['tickets']):
                    start=monotonic();sleep(1.5);view=call_http(base,'session',token);blocked_seconds+=monotonic()-start;continue
                reasons_for_stop='no_available_action';break
            if counts['model_calls']>=P['max_model_calls_per_session']:
                reasons_for_stop='model_budget';break
            request={'profile':profile,'screen':page,'previous_actions':prior}
            wire('decision',participant=sid,request=request)
            started=monotonic()
            raw=sys.stdin.readline()
            if not raw: raise RuntimeError('Gateway disconnected')
            turn=json.loads(raw)
            elapsed=monotonic()-started
            actor_seconds+=elapsed
            counts['model_calls']+=1
            if turn.get('status')!='ok':
                reasons_for_stop='model_gateway_failure'
                trace.write(json.dumps({'screen':page,'status':reasons_for_stop})+'\n');trace.flush()
                break
            usage=turn['usage']
            for field in ('input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens'):
                counts[field]+=usage.get(field,0)
            answer=privacy.project(turn['answer'])
            trace.write(json.dumps({'screen':page,'answer':answer,'usage':usage,'model_seconds':round(elapsed,3)})+'\n');trace.flush()
            try:
                submission=payload(answer,page,view)
            except (TypeError, ValueError) as err:
                prior.append({'action':'Invalid','feedback':str(err)})
                counts['invalid_selections']+=1
                view=call_http(base,'session',token);continue
            prior.append({k:v for k,v in answer.items() if k in ('ticket','action','skills','reason','override_id')})
            if answer['action']=='Finish':
                reasons_for_stop='operator_finished';break
            if answer['action']=='Wait':
                sleep(min(5,view['seconds_remaining']))
                view=call_http(base,'session',token);continue
            # One dispatch. After an uncertain response only read the session.
            counts['ui_submissions']+=1
            try:
                view=call_http(base,'action',token,submission)
            except (TimeoutError,OSError):
                view=call_http(base,'session',token)
            wire('action_recorded',session=sid,ticket=answer['ticket'],action=answer['action'])
    return {'id':sid,'arm':view['arm'],'started_utc':wall_start,'operator_stop':reasons_for_stop or view['status'],
            'operator_wall_seconds':round(monotonic()-began,3),'model_seconds':round(actor_seconds,3),
            'locked_wait_seconds':round(blocked_seconds,3),'redaction':privacy.audit(),**counts}


def safe_result(ticket):
    outcome = ticket.get('outcome') or {}
    proof = outcome.get('verification') or {}
    rb = proof.get('readback') or {}
    sample = proof.get('signed_in_sample') or {}
    return {**safe_ticket(ticket), 'fixture_condition': ticket['kind'],
            'correct': outcome.get('correct'), 'retries': ticket.get('retries', 0),
            'readback': {k: rb[k] for k in ('percentage', 'override_enabled') if k in rb},
            'signed_in': {k: sample[k] for k in ('enabled', 'disabled', 'stable', 'anonymous_enabled') if k in sample},
            'checkout': {k: v for k, v in (proof.get('checkout') or {}).items()
                         if k in ('signed_in_enabled', 'signed_in_enabled_repeat', 'signed_in_disabled',
                                  'signed_in_disabled_repeat', 'anonymous')},
            'operator_choices': [{k: e[k] for k in ('action', 'skills', 'reason', 'override_id') if k in e}
                                 for e in ticket['events']]}

def load_checkpoint(root, digest):
    report = json.loads((root / 'summary.json').read_bytes())
    if (report['status'] != 'running' or not report['cohort'].startswith(P['cohort'] + '_')
            or report['original_v2_sha256'] != digest or report['pilot_limit'] != 4
            or report['protocol_sha256'] != hashlib.sha256(SETUP.read_bytes()).hexdigest()
            or [r['id'] for r in report['sessions']] != ['S01', 'S02']):
        raise ValueError('The expected running evaluation pilot checkpoint was not found.')
    native.COHORT_FLAGS[report['cohort']] = report['flag']
    engine = native.NativeExperiment.from_file(root / 'native/native.json')
    if engine.experiment_id != report['experiment_id'] or engine.experiment_id != 9:
        raise ValueError('The scoped native experiment differs from the checkpoint.')
    db = Store(root / 'pilot.sqlite', {'cohort': engine.cohort, 'protocol_sha256': digest})
    with db.connect() as conn:
        rows = conn.execute('SELECT identity, state FROM participants ORDER BY rowid').fetchall()
    if len(rows) != 3 or sorted(p.name for p in root.glob('S*.jsonl')) != ['S01.jsonl','S02.jsonl']:
        raise ValueError('The pilot trace set or admission count differs from the checkpoint.')
    for (_, encoded), row in zip(rows[:2], report['sessions']):
        state = json.loads(encoded)
        if state['arm'] != row['arm'] or any(not (t['outcome'] or {}).get('terminal') for t in state['tickets']):
            raise ValueError('A completed participant does not match its frozen result.')
    identity, encoded = rows[2]
    state = json.loads(encoded)
    if (state['arm'] is not None or state['first_exposure'] is not None or state['exposure'] is not None
            or state['conversion'] is not None or any(t['events'] or t['outcome'] or t['applying']
                                                        for t in state['tickets'])):
        raise ValueError('The interrupted participant already opened or acted.')
    # Rotate only the never-delivered local capability for the waiting pilot. Identity, fixtures,
    # original scorer state, dashboard events and the two completed participants remain the same.
    if engine.assignment(identity) != P['sessions'][2][0]:
        raise ValueError('The original waiting identity no longer has its preselected arm.')
    token = secrets.token_urlsafe(32)
    with db.connect() as conn:
        changed = conn.execute('UPDATE participants SET token = ? WHERE identity = ? AND state = ?',
                               (token_digest(token), identity, encoded)).rowcount
        if changed != 1:
            raise ValueError('Concurrent pilot admission prevented safe resumption.')
    PILOT_COHORTS.add(engine.cohort)
    report['admission_recovery'] = {'session':'S03', 'stage':'initial HTTP GET',
                                    'error':'HTTP 503', 'original_exposure':False,
                                    'original_model_turns':0,'original_drill_actions':0,
                                    'reused_identity':True, 'reused_fixtures':True,
                                    'operator_interventions':0,'infrastructure_interventions':1}
    ids = {r[0]: 'S%02d' % (i+1) for i, r in enumerate(rows)}
    # No new native exposure occurs while screening the final Manual identity.
    identities = paired_identities(engine, P['run'])
    return report, engine, db, ids, identities, (token, identity)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--flagsmith-bin',required=True)
    parser.add_argument('--resume-unopened-third', action='store_true',
                        help='Recover the single known admission interruption in native pilot 9')
    args=parser.parse_args();root=args.output.resolve()
    original,digest=load_protocol()
    assert digest==P['source_v2_protocol_sha256'] and original['participant_limit_seconds']==P['participant_limit_seconds']
    protocol={**original,'collection_cutoff_utc':P['collection_cutoff_utc']}
    waiting = None
    if args.resume_unopened_third:
        report,native_exp,db,ids,identities,waiting = load_checkpoint(root,digest)
    else:
        root.mkdir(mode=0o700,exist_ok=False)
        save(root,'frozen-protocol.json',P)
        native_exp=setup(root,args.flagsmith_bin)
        identities=balanced_identities(native_exp,P['run'],P['sessions'])
        report={'status':'running','source_commit':P['source_commit'],'protocol_sha256':hashlib.sha256(SETUP.read_bytes()).hexdigest(),
                'original_v2_sha256':digest,'cohort':native_exp.cohort,'flag':native_exp.flag,'experiment_id':native_exp.experiment_id,
                'model':P['model'],'reasoning_effort':P['reasoning_effort'],'sessions':[],'human_interventions':0,
                'pilot_limit':len(P['sessions']),'infrastructure':'Existing staging VM for evaluation backend and trace storage. OpenAI hosted inference via ChatGPT subscription. Browser-free participant surface.'}
        ids={}
        db=Store(root/'pilot.sqlite',{'cohort':native_exp.cohort,'protocol_sha256':digest})
    save(root,'summary.json',report)
    wire('setup',experiment_id=native_exp.experiment_id,cohort=native_exp.cohort)
    fixture=FixtureService(args.flagsmith_bin)
    with ThreadPoolExecutor(max_workers=1) as jobs:
        drill=Drill(db,native_exp,fixture,catalog(),protocol,jobs)
        with ThreadingHTTPServer(('127.0.0.1',0),handler(drill)) as server:
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            base=f'http://127.0.0.1:{server.server_port}'
            try:
                for index,(arm,persona) in enumerate(P['sessions'],1):
                    if index <= len(report['sessions']):
                        continue
                    start=monotonic()
                    if waiting is not None:
                        token, identity = waiting
                        waiting = None
                    else:
                        token,identity=drill.invite(pilot_identity=identities[arm].pop())
                    ids[identity]='S%02d'%index
                    elapsed=None if args.resume_unopened_third and index==3 else round(monotonic()-start,3)
                    row=session(root,index,PROFILES[persona],token,base,drill)
                    assert row['arm']==arm
                    report['sessions'].append({**row,'profile':persona+1,'provisioning_seconds':elapsed})
                    save(root,'summary.json',report);wire('session_finished',session=row['id'],state=row['operator_stop'])
                # Every opened participant stays in the denominator until the scoring clock settles.
                for state in db.all():
                    if state.get('first_exposure') and drill.view(state)['status']=='open':
                        import time
                        sleep(max(0,drill.deadline(state)-time.time())+.1)
                ledger=drill.export()
                report['ledger_counts']=ledger['counts']
                report['ledger']=[{'id':ids[r['identity']],'arm':r['arm'],'pass':r['passed'],'status':r['status'],
                                    'exposure':r['exposure'],'conversion':r['conversion'],
                                    'tickets':[safe_result(t) for t in r['tickets']]}
                                   for r in ledger['participants']]
                expected={k:{'exposures':v['exposed'],'conversions':v['passed']} for k,v in ledger['counts'].items()}
                save(root,'summary.json',report)
                sleep(60)
                for attempt in range(5):
                    matched=native_exp.reconcile(expected,refresh=attempt in (0,3))
                    if matched['status']=='matched':break
                    sleep(12)
                report['native']={k:matched[k] for k in ('status','counts','exposure_chart','exact_match','as_of')}
                report['status']='pilot_complete';save(root,'summary.json',report);wire('summary',report=report)
            finally:
                server.shutdown();thread.join()


if __name__=='__main__':
    os.umask(0o077)
    main()

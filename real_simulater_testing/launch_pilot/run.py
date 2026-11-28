"""Backend controller. Run on the evaluation backend; stdin/stdout serve the model gateway."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import monotonic, sleep, time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import argparse
import hashlib
import fcntl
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
from drill import Drill, DrillError, Store, PILOT_COHORTS, load_protocol, token_digest
from fixtures import FixtureService, SkillError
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
        arm = transient_read(lambda: native_exp.assignment(identity))
        if len(selected[arm]) < need[arm]:
            selected[arm].append(identity)
        if all(len(selected[arm]) == need[arm] for arm in need):
            return selected
    raise RuntimeError('Could not enroll the planned native arms without opening a participant.')


def transient_read(call):
    for attempt in range(3):
        try:
            return call()
        except native.NativeExperimentError:
            if attempt == 2:
                raise
            sleep(2 ** attempt)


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
        except OSError:
            if body is not None or attempt == 2:
                raise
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
            if not raw: raise EOFError('Gateway disconnected')
            turn=json.loads(raw)
            elapsed=monotonic()-started
            actor_seconds+=elapsed
            counts['model_calls']+=1
            if turn.get('status')!='ok':
                reasons_for_stop='model_gateway_failure'
                trace.write(json.dumps({'screen':page,'status':reasons_for_stop,'diagnostic_class':turn.get('diagnostic_class'), 'model_seconds':round(elapsed,3)})+'\n');trace.flush()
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
            before = drill.store.get(token_digest(token))
            try:
                view=call_http(base,'action',token,submission)
            except OSError:
                view=call_http(base,'session',token)
                after = drill.store.get(token_digest(token))
                if all(len(old['events']) == len(new['events']) for old,new in zip(before['tickets'],after['tickets'])):
                    reasons_for_stop='unconfirmed_action'
                    break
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


def recovered_row(root, sid, state):
    """Preserve the exposed slot. Only report usage for responses actually in its trace."""
    turns = []
    trace = root / (sid + '.jsonl')
    if trace.is_file():
        with trace.open() as handle:
            for line in handle:
                try:
                    turns.append(json.loads(line))
                except ValueError:
                    # A partial last line may remain after a process interruption.
                    if handle.read():
                        raise ValueError('A participant trace has a damaged interior record.') from None
                    break
    return {
        'id': sid, 'arm': state['arm'], 'operator_stop': 'controller_interrupted',
        'started_utc': datetime.fromtimestamp(state['first_exposure'], timezone.utc).isoformat(),
        'observed_model_responses': len(turns), 'model_calls': None,
        'model_seconds': None, 'locked_wait_seconds': None, 'operator_wall_seconds': None,
        'ui_submissions': None, 'invalid_selections': None, 'redaction': None,
        'observed_usage': {k: sum((turn.get('usage') or {}).get(k, 0) for turn in turns)
                           for k in ('input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens')},
        **dict.fromkeys(('input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens')),
    }


def bind_unopened(db, identity):
    """Rotate only a capability for the same unexposed identity and its original fixture pair."""
    with db.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        encoded, = conn.execute('SELECT state FROM participants WHERE identity=?', (identity,)).fetchone()
        state = json.loads(encoded)
        if (any(state[k] is not None for k in ('arm','first_exposure','exposure','conversion'))
                or any(t['events'] or t['outcome'] or t['applying'] for t in state['tickets'])):
            raise ValueError('Cannot issue a new capability for an exposed or used slot.')
        token = secrets.token_urlsafe(32)
        conn.execute('UPDATE participants SET token=? WHERE identity=?', (token_digest(token), identity))
        return token


def native_current(result, expected, snapshot):
    if (result.get('status') != 'matched' or result.get('exact_match') is not True
            or result.get('counts') != expected):
        return False
    chart = result.get('exposure_chart') or {}
    if chart.get('excluded_identities') != 0 or chart.get('counts') != {arm: r['exposures'] for arm,r in expected.items()}:
        return False
    try:
        return all(datetime.fromisoformat(result['as_of'][view].replace('Z','+00:00')) >= snapshot
                   for view in ('results','exposures'))
    except (KeyError, AttributeError, TypeError, ValueError):
        return False


def reconcile_measured(root, report, drill, engine, ids):
    # The executor may outlive the visible model session. The caller has joined all jobs.
    for state in drill.store.all():
        if state['first_exposure'] is not None and drill.view(state)['status'] == 'open':
            sleep(max(0, drill.deadline(state) - time()) + .1)
    ledger = drill.export()
    report['ledger_counts'] = ledger['counts']
    report['ledger'] = [
        {'id': ids[r['identity']], 'arm': r['arm'], 'pass': r['passed'], 'status': r['status'],
         'exposure': r['exposure'], 'conversion': r['conversion'], 'tickets': [safe_result(t) for t in r['tickets']]}
        for r in ledger['participants']]
    expected = {arm: {'exposures': row['exposed'], 'conversions': row['passed']} for arm,row in ledger['counts'].items()}
    report.setdefault('scoring_settled_utc', datetime.now(timezone.utc).isoformat())
    snapshot = datetime.fromisoformat(report['scoring_settled_utc'])
    report['status'] = 'stopped' if report.get('stop_reason') else 'awaiting_reconciliation'
    save(root,'summary.json',report)
    matched = False
    for attempt in range(8):
        try:
            result = engine.reconcile(expected, refresh=attempt % 3 == 0)
        except native.NativeExperimentError:
            report['native'] = {'status':'unavailable'}
        else:
            report['native'] = {k:result[k] for k in ('status','counts','exposure_chart','exact_match','as_of')}
            matched = native_current(result, expected, snapshot)
            report['native']['fresh_after_scoring'] = matched
            if matched:
                break
        if attempt < 7:
            sleep(15)
    planned = {arm: sum(a == arm for a,_ in P['sessions']) for arm in expected}
    all_slots = (len(report['sessions']) == len(P['sessions'])
                 and len(report['ledger']) == len(P['sessions'])
                 and all(row['exposures'] == planned[arm] for arm,row in expected.items()))
    if all_slots and matched and not report.get('stop_reason'):
        report['status'] = 'measured_complete'
    save(root,'summary.json',report)
    wire('summary',report=report)
    return 0 if report['status'] == 'measured_complete' else 2


def measured_slots(root, report, drill, identities, base):
    existing = {r['identity']: r for r in drill.store.all()}
    if not set(existing).issubset(identities) or len(set(identities)) != len(P['sessions']):
        raise ValueError('Measured ledger and allocation disagree.')
    if len(report['sessions']) > len(identities):
        raise ValueError('Measured summary exceeds the frozen schedule.')
    for i, (identity, (arm, persona)) in enumerate(zip(identities, P['sessions'])):
        sid = f'S{i+1:02d}'
        state = existing.get(identity)
        if i < len(report['sessions']):
            row = report['sessions'][i]
            if (not state or state['arm'] != arm or state['first_exposure'] is None or row['arm'] != arm
                    or row['id'] != sid or row['profile'] != persona + 1):
                raise ValueError('A finished slot differs from the frozen assignment.')
            continue
        if report.get('stop_reason'):
            break
        if state and state['first_exposure'] is not None:
            row = recovered_row(root, sid, state)
            elapsed = None
        else:
            if time() + P['participant_limit_seconds'] > drill.cutoff:
                report['stop_reason'] = 'collection_cutoff'
                break
            if state:
                token = bind_unopened(drill.store, identity)
                elapsed = report.get('active',{}).get('provisioning_seconds')
            else:
                if report.get('active',{}).get('stage') == 'provisioning':
                    report['stop_reason'] = 'provisioning_outcome_unconfirmed'
                    break
                report['active'] = {'id':sid,'stage':'provisioning'}
                save(root,'summary.json',report)
                began = monotonic()
                try:
                    token, admitted = drill.invite(pilot_identity=identity)
                except DrillError as error:
                    report['stop_reason'] = 'collection_cutoff' if error.status == 410 else 'provisioning_requires_readback'
                    break
                except (SkillError, OSError) as error:
                    report['provisioning_error_class'] = type(error).__name__
                    report['stop_reason'] = 'provisioning_requires_readback'
                    break
                if admitted != identity:
                    raise ValueError('Fixture admission returned a different stable identity.')
                elapsed = round(monotonic()-began, 3)
            report['active'] = {'id':sid, 'stage':'admitted','provisioning_seconds':elapsed}
            save(root,'summary.json',report)
            while True:
                try:
                    row = session(root,i+1,PROFILES[persona],token,base,drill)
                    break
                except ValueError:
                    report['stop_reason'] = 'participant_interface_validation_failed'
                    state = drill.store.get(token_digest(token))
                    if state['first_exposure'] is None:
                        return
                    row = recovered_row(root, sid, state)
                    break
                except (EOFError,OSError) as error:
                    state = drill.store.get(token_digest(token))
                    if state['first_exposure'] is not None:
                        row = recovered_row(root,sid,state)
                        break
                    if isinstance(error,HTTPError) and error.code == 410:
                        report['stop_reason'] = 'collection_cutoff'
                        return
                    if infrastructure_failure(report, sid, 'admission_read'):
                        return
                    save(root,'summary.json',report)
                    sleep(3)
        if row['arm'] != arm:
            raise ValueError('The opened assignment differs from its frozen arm.')
        state = next(s for s in drill.store.all() if s['identity'] == identity)
        backend_error = any((t['outcome'] or {}).get('status') in ('indeterminate','technical_non_pass')
                            for t in state['tickets'])
        delivery_uncertain = any(state[k] in ('attempted','delivery_unknown') for k in ('exposure','conversion'))
        failure = row['operator_stop'] in ('controller_interrupted','unconfirmed_action','model_gateway_failure')
        if failure or backend_error or delivery_uncertain:
            cause = row['operator_stop'] if failure else ('native_delivery_uncertain' if delivery_uncertain else 'backend_failure')
            infrastructure_failure(report, sid, cause)
        else:
            report['consecutive_infrastructure_failures'] = 0
        report['sessions'].append({**row, 'profile':persona+1,'provisioning_seconds':elapsed})
        report.pop('active',None)
        save(root,'summary.json',report)
        wire('session_finished',session=sid,state=row['operator_stop'])


def infrastructure_failure(report, sid, stage):
    report.setdefault('infrastructure_failures', []).append({'id':sid,'stage':stage})
    report['consecutive_infrastructure_failures'] = report.get('consecutive_infrastructure_failures',0) + 1
    if report['consecutive_infrastructure_failures'] >= 2 and not report.get('stop_reason'):
        report['stop_reason'] = 'two_consecutive_infrastructure_failures'
    return bool(report.get('stop_reason'))


def measured_run(args, original, digest):
    root = args.output.resolve()
    if not args.resume:
        cutoff = datetime.fromisoformat(P['collection_cutoff_utc'].replace('Z','+00:00')).timestamp()
        if time() + P['participant_limit_seconds'] > cutoff:
            raise ValueError('Admission has already closed under this measured protocol.')
        root.mkdir(mode=0o700, exist_ok=False)
    setup_hash = hashlib.sha256(SETUP.read_bytes()).hexdigest()
    with (root / 'controller.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if args.resume:
            report = json.loads((root/'summary.json').read_bytes())
            if (report.get('run_type') != 'measured' or report['original_v2_sha256'] != digest
                    or report['protocol_sha256'] != setup_hash or report['pilot_limit'] != len(P['sessions'])
                    or not report['cohort'].startswith(P['cohort'] + '_')
                    or report['flag'] != 'ship_or_hold_' + report['cohort']
                    or json.loads((root/'frozen-protocol.json').read_bytes()) != P):
                raise ValueError('This output belongs to a different protocol or run.')
            native.COHORT_FLAGS[report['cohort']] = report['flag']
            engine = native.NativeExperiment.from_file(root/'native/native.json')
            if engine.cohort != report['cohort'] or engine.experiment_id != report['experiment_id']:
                raise ValueError('This native experiment differs from the measured checkpoint.')
            if report['status'] == 'measured_complete':
                wire('summary',report=report)
                return 0
            PILOT_COHORTS.add(engine.cohort)
        else:
            save(root,'frozen-protocol.json',P)
            engine = setup(root,args.flagsmith_bin)
            report = {'status':'running','run_type':'measured','source_commit':P['source_commit'],
                      'original_v2_sha256':digest,'protocol_sha256':setup_hash,'cohort':engine.cohort,
                      'flag':engine.flag,'experiment_id':engine.experiment_id,'model':P['model'],
                      'reasoning_effort':P['reasoning_effort'],'sessions':[],'human_interventions':0,
                      'pilot_limit':len(P['sessions'])}
            save(root,'summary.json',report)
        db = Store(root/'pilot.sqlite', {'cohort':engine.cohort,'protocol_sha256':digest})
        allocation = root/'allocation.json'
        if allocation.is_file():
            identities = json.loads(allocation.read_bytes())
        else:
            if db.all() or report['sessions']:
                raise ValueError('An active cohort has no allocation checkpoint.')
            groups = balanced_identities(engine,P['run'],P['sessions'])
            identities = [groups[arm].pop() for arm,_ in P['sessions']]
            save(root,allocation.name,identities)
        if len(identities) != len(P['sessions']):
            raise ValueError('Allocation does not cover the frozen schedule.')
        ids = {identity:f'S{i+1:02d}' for i,identity in enumerate(identities)}
        wire('setup',experiment_id=engine.experiment_id,cohort=engine.cohort,protocol_sha256=setup_hash)
        protocol = {**original, 'collection_cutoff_utc':P['collection_cutoff_utc']}
        with ThreadPoolExecutor(max_workers=1) as jobs:
            drill = Drill(db,engine,FixtureService(args.flagsmith_bin),catalog(),protocol,jobs)
            with ThreadingHTTPServer(('127.0.0.1',0),handler(drill)) as server:
                thread = Thread(target=server.serve_forever,daemon=True)
                thread.start()
                try:
                    measured_slots(root,report,drill,identities,f'http://127.0.0.1:{server.server_port}')
                finally:
                    server.shutdown()
                    thread.join()
        return reconcile_measured(root, report, drill, engine, ids)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--output',required=True,type=Path)
    parser.add_argument('--flagsmith-bin',required=True)
    parser.add_argument('--resume-unopened-third', action='store_true',
                        help='Recover the single known admission interruption in native pilot 9')
    parser.add_argument('--resume', action='store_true', help='Resume or reconcile this same measured cohort.')
    args=parser.parse_args();root=args.output.resolve()
    original,digest=load_protocol()
    assert digest==P['source_v2_protocol_sha256'] and original['participant_limit_seconds']==P['participant_limit_seconds']
    measured = SETUP.resolve() != Path(__file__).with_name('protocol.json').resolve() and len(P['sessions']) > 4
    if args.resume_unopened_third and measured:
        parser.error('Legacy experiment 9 recovery cannot operate on measured cohorts.')
    if measured:
        return measured_run(args,original,digest)
    if args.resume:
        parser.error('--resume requires a measured protocol.')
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
    sys.exit(main())

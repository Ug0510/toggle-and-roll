"""A service failure may retry a read. A pilot action is dispatched exactly once."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from unittest import TestCase, mock

from . import run


class ServiceFailure(TestCase):
    def setUp(self):
        self.counts = {"GET": 0, "POST": 0}
        counts = self.counts

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                counts["GET"] += 1
                if counts["GET"] <= 2:
                    self.send_error(503)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"open": true}')

            def do_POST(self):
                counts["POST"] += 1
                self.send_error(503)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.base = "http://127.0.0.1:" + str(server.server_port)
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    @mock.patch.object(run, "sleep")
    def test_session_read_recovers_after_two_transient_failures(self, pause):
        self.assertEqual(run.call_http(self.base, "session", "fixture"), {"open": True})
        self.assertEqual(self.counts, {"GET": 3, "POST": 0})
        self.assertEqual(pause.call_count, 2)

    @mock.patch.object(run, "sleep")
    def test_apply_failure_never_reposts(self, pause):
        with self.assertRaises(HTTPError) as caught:
            run.call_http(self.base, "action", "fixture", {"ticket": "1", "action": "apply"})
        caught.exception.close()
        self.assertEqual(self.counts, {"GET": 0, "POST": 1})
        pause.assert_not_called()


class MeasuredRecovery(TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from layer4.test_drill import Fixtures, Native, CATALOG
        from datetime import datetime, timedelta, timezone
        self.space = tempfile.TemporaryDirectory()
        self.addCleanup(self.space.cleanup)
        self.root = Path(self.space.name)
        self.native = Native()
        self.store = run.Store(self.root / 'ledger', {'cohort':'pilot'})
        protocol = {**run.load_protocol()[0], 'collection_cutoff_utc':(datetime.now(timezone.utc) + timedelta(days=1)).isoformat()}
        self.drill = run.Drill(self.store,self.native,Fixtures(),CATALOG,protocol,None)
        self.report = {'sessions':[]}
        self.ids = ['participant-01','participant-02','participant-03']
        self.plan = [('manual',0),('assisted',1),('manual',1)]
        self.native.arms = {identity:arm for identity,(arm,_) in zip(self.ids,self.plan)}
        for patcher in (mock.patch.dict(run.P, sessions=self.plan), mock.patch.object(run,'wire'),
                        mock.patch.object(run,'sleep')):
            patcher.start()
            self.addCleanup(patcher.stop)

    def slots(self, operator):
        with mock.patch.object(run,'session',side_effect=operator) as sessions:
            run.measured_slots(self.root,self.report,self.drill,self.ids,'unused')
        return sessions

    def finish(self, root, index, profile, token, base, drill):
        view = drill.open(token)
        return {'arm':view['arm'], 'id':f'S{index:02d}', 'operator_stop':'operator_finished'}

    def test_retry_unopened_same_identity_and_preserve_completed_slots(self):
        failed = False
        def operator(*args):
            nonlocal failed
            if not failed:
                failed = True
                raise OSError('fixture service failure')
            return self.finish(*args)
        self.assertEqual(self.slots(operator).call_count,4)
        self.assertEqual(len(self.native.exposures),3)
        self.assertEqual(len(self.store.all()),3)
        self.slots(self.finish).assert_not_called()
        self.assertEqual(self.report['consecutive_infrastructure_failures'],0)

    def test_opened_interruptions_stay_in_denominator_and_trigger_stop(self):
        def operator(*args):
            self.finish(*args)
            raise EOFError()
        self.assertEqual(self.slots(operator).call_count,2)
        self.assertEqual(self.report['stop_reason'],'two_consecutive_infrastructure_failures')
        self.assertEqual([r['id'] for r in self.report['sessions']], ['S01','S02'])
        self.assertEqual(len(self.drill.export()['participants']),2)
        self.assertTrue(all(r['model_calls'] is None for r in self.report['sessions']))

    def test_resume_handles_opened_and_unopened_without_renewing_exposure(self):
        opened,_ = self.drill.invite(pilot_identity=self.ids[0])
        self.drill.open(opened)
        unopened,_ = self.drill.invite(pilot_identity=self.ids[1])
        with self.assertRaises(ValueError):
            run.bind_unopened(self.store,self.ids[0])
        self.assertEqual(self.slots(self.finish).call_count,2)
        self.assertEqual(self.report['sessions'][0]['operator_stop'],'controller_interrupted')
        self.assertEqual([identity for identity,arm in self.native.exposures],self.ids)
        with self.assertRaises(run.DrillError):
            self.store.get(run.token_digest(unopened))

    def test_unknown_provisioning_is_not_replayed(self):
        self.report['active'] = {'id':'S01','stage':'provisioning'}
        self.slots(self.finish).assert_not_called()
        self.assertEqual(self.report['stop_reason'],'provisioning_outcome_unconfirmed')
        self.assertEqual(self.store.all(),[])

    def test_freshness_requires_both_views_exact_counts_and_no_exclusions(self):
        from datetime import datetime, timezone
        snapshot = datetime(2026,1,2,tzinfo=timezone.utc)
        expected = {'manual':{'exposures':1,'conversions':0}, 'assisted':{'exposures':1,'conversions':1}}
        result = {'status':'matched','counts':expected,'exact_match':True,
                  'exposure_chart':{'counts':{'manual':1,'assisted':1},'excluded_identities':0},
                  'as_of':{'results':snapshot.isoformat(), 'exposures':snapshot.isoformat()}}
        self.assertTrue(run.native_current(result, expected, snapshot))
        for key in ('results','exposures'):
            self.assertFalse(run.native_current({**result,'as_of':{**result['as_of'],key:'2026-01-01T00:00:00Z'}},expected,snapshot))
        for change in ({'counts':{}}, {'exact_match':False}, {'exposure_chart':{'excluded_identities':1}}):
            self.assertFalse(run.native_current({**result,**change},expected,snapshot))

    def test_40_slot_controller_requires_exact_warehouse_and_can_reconcile_on_resume(self):
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace
        from layer4.test_drill import Fixtures, CATALOG
        plan = [['manual',0],['assisted',0],['assisted',1],['manual',1]] * 10
        args = SimpleNamespace(output=self.root/'measured',flagsmith_bin='unused',resume=False)
        engine = self.native
        engine.cohort = 'test_measured_abcd'
        engine.experiment_id = 23
        engine.flag = 'ship_or_hold_' + engine.cohort
        selected = {'manual':[],'assisted':[]}
        for i,(arm,_) in enumerate(plan):
            identity = f'test-{i}'
            engine.arms[identity] = arm
            selected[arm].append(identity)
        def operator(root, index, profile, token, base, drill):
            view = run.call_http(base,'session',token)
            for ticket in view['tickets']:
                run.call_http(base,'action',token,{'action':'hold','ticket':ticket['id'],'reason':'other','override_id':None})
            return {'id':f'S{index:02d}', 'arm':view['arm'], 'operator_stop':'completed'}
        stale = True
        def dashboard(expected, refresh):
            now = datetime.now(timezone.utc) - (timedelta(days=1) if stale else timedelta(0))
            return {'status':'matched','counts':expected,'exact_match':True,
                    'as_of':{key:now.isoformat() for key in ('exposures','results')},
                    'exposure_chart':{'counts':{arm:row['exposures'] for arm,row in expected.items()},'excluded_identities':0}}
        from contextlib import ExitStack
        with ExitStack() as stack:
            for patcher in (mock.patch.dict(run.P,sessions=plan,cohort='test_measured',collection_cutoff_utc=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()),
                            mock.patch.object(run,'setup',return_value=engine),
                            mock.patch.object(run,'balanced_identities',return_value=selected),
                            mock.patch.object(run,'FixtureService',return_value=Fixtures()),
                            mock.patch.object(run,'catalog',return_value=CATALOG),
                            mock.patch.object(run,'session',side_effect=operator),
                            mock.patch.object(engine,'reconcile',side_effect=dashboard,create=True),
                            mock.patch.object(run.native.NativeExperiment,'from_file',return_value=engine)):
                stack.enter_context(patcher)
            run.PILOT_COHORTS.add(engine.cohort)
            self.addCleanup(run.PILOT_COHORTS.discard, engine.cohort)
            self.addCleanup(run.native.COHORT_FLAGS.pop, engine.cohort, None)
            original,digest = run.load_protocol()
            self.assertEqual(run.measured_run(args,original,digest),2)
            self.assertEqual(run.json.loads((args.output/'summary.json').read_bytes())['status'],'awaiting_reconciliation')
            self.assertEqual(len(engine.exposures),40)
            stale = False
            args.resume = True
            self.assertEqual(run.measured_run(args,original,digest),0)
            result = run.json.loads((args.output/'summary.json').read_bytes())
            self.assertEqual(result['status'],'measured_complete')
            self.assertEqual(result['ledger_counts'],{arm:{'exposed':20,'passed':0} for arm in ('manual','assisted')})
            self.assertEqual(len(engine.exposures),40)

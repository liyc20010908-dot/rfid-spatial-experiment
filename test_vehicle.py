import csv
from dataclasses import asdict
import json
import queue
import sqlite3
from pathlib import Path
import tempfile
import time
import tkinter as tk
import unittest
from unittest.mock import patch

from analysis import condition_summaries, summarize
from test_spatial import fixture
from vehicle import DEMO_CRITERIA, SimulatedVehicle, VehicleWorker, align_speed, speed_evidence


class VehicleTests(unittest.TestCase):
    def test_setting_target_does_not_move_and_moving_rejects_setting(self):
        worker = VehicleWorker(SimulatedVehicle())
        worker.start()
        self.addCleanup(worker.join, 1)
        self.addCleanup(worker.stop_requested.set)

        def next_event(kind):
            for _ in range(20):
                event = worker.events.get(timeout=1)
                if event['kind'] == kind:
                    return event
            self.fail(f'Missing {kind}')

        self.assertEqual(next_event('feedback')['speed_mps'], 0)
        worker.request('target', 0.4)
        self.assertTrue(next_event('target_result')['accepted'])
        self.assertTrue(next_event('feedback')['stationary'])
        worker.request('simulate_motion', True)
        self.assertEqual(next_event('feedback')['speed_mps'], 0.4)
        worker.request('target', 0.6)
        self.assertFalse(next_event('target_result')['accepted'])
        self.assertEqual(next_event('feedback')['speed_mps'], 0.4)
        worker.request('simulate_motion', False)
        self.assertTrue(next_event('feedback')['stationary'])

    def test_worker_drops_connection_on_overflow(self):
        worker = VehicleWorker(SimulatedVehicle())
        worker.events = queue.Queue(maxsize=1)
        worker.start()
        worker.join(2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(worker.fault, '车速队列积压')
        with self.assertRaises(ValueError):
            worker.request('target', 0.4)

    def test_alignment_uses_only_prior_fresh_samples(self):
        samples = [{'t': 0.1, 'speed_mps': 0.4}, {'t': 0.7, 'speed_mps': 0.5}]
        reads = [{'t': t} for t in (0.05, 0.2, 0.6, 0.7)]
        joined = list(align_speed(reads, samples, 0.35))
        self.assertEqual([r['vehicle_speed_mps'] for r in joined], [None, 0.4, None, 0.5])
        self.assertEqual([r['vehicle_speed_status'] for r in joined], ['missing', 'fresh', 'stale', 'fresh'])
        self.assertAlmostEqual(joined[2]['vehicle_speed_age_s'], 0.5)

    def test_speed_coverage_is_time_weighted_and_gaps_reset_steady_duration(self):
        criteria = asdict(DEMO_CRITERIA)
        rows = [{'t': t, 'speed_mps': 0.4} for t in (-0.1, 0.1, 0.6, 0.8)]
        result = speed_evidence(rows, 0.4, 1.0, criteria)
        self.assertAlmostEqual(result['vehicle_coverage'], 0.85)
        self.assertAlmostEqual(result['vehicle_steady_s'], 0.45)
        self.assertFalse(result['vehicle_speed_valid'])
        rows.insert(2, {'t': 0.4, 'speed_mps': 0.4})
        result = speed_evidence(rows, 0.4, 1.0, criteria)
        self.assertAlmostEqual(result['vehicle_mean_mps'], 0.4)
        self.assertAlmostEqual(result['vehicle_coverage'], 1)
        self.assertTrue(result['vehicle_speed_valid'])

    def test_manual_and_vehicle_speed_results_remain_separate(self):
        project = fixture()
        project.data['settings'].update(track_m=0.4, target_speed_mps=0.4)
        manual = project.snapshot('C01', 1, 2, 0, 'dynamic')
        vehicle = dict(manual, vehicle=dict(source='vehicle_simulated', criteria=asdict(DEMO_CRITERIA)))
        samples = [{'t': t, 'speed_mps': 0.4} for t in (0, 0.25, 0.5, 0.75)]
        result = summarize(vehicle, [], [], 1, vehicle_samples=samples)
        self.assertTrue(result['speed_valid'])
        self.assertEqual(result['rfid_result'], 'FAIL')
        self.assertEqual(result['result'], 'FAIL')
        self.assertEqual(summarize(vehicle, [], [], 1)['result'], 'INVALID')
        runs = [dict(conditions=manual, result=summarize(manual, [], [], 1), status='COMPLETE'),
                dict(conditions=vehicle, result=result, status='COMPLETE')]
        self.assertEqual({r['speed_source'] for r in condition_summaries(runs)},
                         {'manual_timing', 'vehicle_simulated'})


class VehicleGuiTests(unittest.TestCase):
    def test_demo_full_pass_then_disconnect_mid_pass(self):
        import app
        with tempfile.TemporaryDirectory() as temp, patch.object(app, 'ROOT', Path(temp)):
            try:
                root = tk.Tk()
            except tk.TclError as error:
                self.skipTest(str(error))
            root.withdraw()
            gui = app.App(root, True, Path(temp) / 'logs', language='en')

            def wait_until(predicate):
                deadline = time.monotonic() + 4
                while not predicate() and time.monotonic() < deadline:
                    root.update()
                    time.sleep(0.01)
                self.assertTrue(predicate())

            with patch('app.messagebox.showerror', side_effect=AssertionError('Unexpected dialog')):
                try:
                    gui.project = fixture()
                    gui.populate()
                    gui.cfg_var.set('C01')
                    gui.install_ok.set(True)
                    gui.connect()
                    gui.connect_vehicle()
                    wait_until(lambda: gui.ready and gui.vehicle_feedback)
                    gui.vars['target_speed_mps'].set('0.4')
                    gui.apply_vehicle_target()
                    wait_until(lambda: gui.vehicle_accepted == 0.4)
                    self.assertEqual(gui.vehicle_feedback['speed_mps'], 0)
                    gui.simulate_vehicle_motion(True)
                    wait_until(lambda: gui.vehicle_feedback['speed_mps'] == 0.4)
                    gui.start_dynamic()
                    self.assertEqual(str(gui.vehicle_target_entry.cget('state')), 'disabled')
                    wait_until(lambda: time.monotonic() - gui.active['t0'] >= 1.0)
                    gui.end_run()

                    first = gui.session.runs()[0]
                    self.assertEqual(first['status'], 'COMPLETE')
                    self.assertTrue(first['result']['vehicle_speed_valid'])
                    self.assertNotEqual(first['result']['manual_speed_mps'], first['result']['actual_speed_mps'])
                    self.assertEqual(gui.session.session_events()[1]['data']['request_id'],
                                     first['conditions']['vehicle']['target_request_id'])
                    with (gui.session.path / 'vehicle_speed.csv').open(encoding='utf-8-sig') as handle:
                        rows = list(csv.DictReader(handle))
                    self.assertGreaterEqual(len(rows), 5)
                    payload = json.JSONDecoder().raw_decode(gui.report_path.read_text().split('const DATA=', 1)[1])[0]
                    self.assertEqual(len(payload['vehicle_speeds']['1']), len(rows))

                    gui.start_dynamic()
                    gui.disconnect_vehicle()
                    wait_until(lambda: gui.active is None)
                    self.assertEqual(gui.session.runs()[1]['status'], 'INTERRUPTED')
                    self.assertIn('VEHICLE_FAULT', [event['kind'] for event in gui.session.events(2)])
                    gui.connect_vehicle()
                    wait_until(lambda: gui.vehicle_feedback is not None)
                    self.assertIsNone(gui.vehicle_accepted)
                    gui.vars['target_speed_mps'].set('3.0')
                    gui.apply_vehicle_target()
                    wait_until(lambda: gui.vehicle_pending is None)
                    self.assertFalse(gui.session.session_events()[-1]['data']['accepted'])
                    self.assertIsNone(gui.vehicle_accepted)

                    gui.vars['target_speed_mps'].set('0.4')
                    gui.apply_vehicle_target()
                    wait_until(lambda: gui.vehicle_accepted == 0.4)
                    gui.simulate_vehicle_motion(True)
                    wait_until(lambda: gui.vehicle_feedback['speed_mps'] == 0.4)
                    gui.start_dynamic()
                    with patch.object(gui.session, 'vehicle_speed',
                                      side_effect=sqlite3.OperationalError('simulated write failure')):
                        wait_until(lambda: gui.active is None)
                    self.assertIsNone(gui.vehicle_worker)
                    self.assertEqual(gui.session.runs()[2]['status'], 'INTERRUPTED')
                    self.assertIn('simulated write failure', gui.session.runs()[2]['result']['reason'])
                    self.assertEqual(len(gui.session.vehicle_speeds(3)), 1)
                finally:
                    if gui.active:
                        gui.end_run(cancel=True)
                    gui.close()

    def test_real_mode_offers_no_vehicle_transport(self):
        import app
        with tempfile.TemporaryDirectory() as temp, patch.object(app, 'ROOT', Path(temp)):
            try:
                root = tk.Tk()
            except tk.TclError as error:
                self.skipTest(str(error))
            root.withdraw()
            gui = app.App(root, False, Path(temp) / 'logs', language='en')
            try:
                self.assertEqual(str(gui.vehicle_buttons['connect'].cget('state')), 'disabled')
                gui.connect_vehicle()
                self.assertIsNone(gui.vehicle_worker)
            finally:
                gui.close()

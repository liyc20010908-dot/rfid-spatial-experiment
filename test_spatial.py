import copy,json,tempfile,unittest,queue,types,sys
from unittest.mock import patch
from pathlib import Path
from model import Geometry,Project,configuration
from storage import Session
from analysis import summarize,cooling_crossing,aggregate
from report import generate
from spatial import build_spatial_profiles, merged_report_configs

def fixture():
    p=Project();p.data['geometry']=Geometry(columns=2,rows=1).to_dict()
    for i,n in enumerate(p.geometry.nodes()):p.bind(n['node'],f'E282403D{i:016X}')
    p.data['configurations']=[configuration('C01','single',[dict(port=1,x_m=0,y_m=0,z_m=1,yaw_deg=0,pitch_deg=0)])]
    return p

class SpatialTests(unittest.TestCase):
    def test_old_database_recovers_and_exports_without_vehicle_columns(self):
        import csv
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            project=fixture()
            old=Session(directory,project.data,False)
            try:
                old.start(project.snapshot('C01',1,2,0,'dynamic'))
            finally:
                old.close()
            database=sqlite3.connect(Path(directory)/'session.sqlite3')
            try:
                with database:
                    database.execute('DROP TABLE vehicle_speeds')
            finally:
                database.close()
            session=Session(directory)
            try:
                self.assertEqual(session.runs()[0]['status'],'INTERRUPTED')
                self.assertEqual(session.vehicle_speeds(1),[])
                session.export()
                with (Path(directory)/'raw_readings.csv').open(encoding='utf-8-sig') as stream:
                    self.assertNotIn('vehicle_speed_mps',next(csv.reader(stream)))
                self.assertFalse((Path(directory)/'vehicle_speed.csv').exists())
            finally:
                session.close()

    def test_config_lifecycle_keeps_history_and_does_not_recycle_ids(self):
        p=fixture()
        antenna=dict(port=1,x_m=0,y_m=0,z_m=1.2,yaw_deg=0,pitch_deg=0)
        self.assertEqual(p.save_configuration('corrected',[antenna],{},config_id='C01')['id'],'C01')
        unused=p.save_configuration('mistake',[antenna],{})
        self.assertEqual(unused['id'],'C02')
        self.assertEqual(p.remove_or_restore_configuration('C02'),'deleted')
        p=Project(json.loads(json.dumps(p.data)))
        self.assertEqual(p.save_configuration('new',[antenna],{})['id'],'C03')
        saved=p.snapshot('C01',1,1.5,0,'plane')
        p.note_configuration_use(['C01','C09'])
        with self.assertRaises(ValueError):p.save_configuration('wrong',[antenna],{},config_id='C01')
        p.save_configuration_names('C01',{'en':'Recorded setup'})
        self.assertEqual(p.remove_or_restore_configuration('C01'),'archived')
        self.assertEqual([c['id'] for c in p.active_configurations],['C03'])
        with self.assertRaises(ValueError):p.snapshot('C01',1,1.5,0,'plane')
        report_cfg=merged_report_configs(p.data,[{'conditions':saved}])[0]
        self.assertEqual(report_cfg['display_names']['en'],'Recorded setup')
        self.assertNotIn('archived',saved['config'])
        self.assertEqual(saved['config']['antennas'][0]['z_m'],1.2)
        self.assertEqual(p.remove_or_restore_configuration('C01'),'restored')
        self.assertEqual(p.save_configuration('newer',[antenna],{})['id'],'C10')

    def test_spatial_profiles_use_worst_gap_and_separate_settings_and_actual_depths(self):
        p=fixture()
        p.data['settings'].update(repeats=1,temperature_min_reads=2,min_reads=2)
        p.save_configuration('another',p.get_configuration('C01')['antennas'],{})
        runs=[]
        for cfg,depth,times in [('C01',1.5,[.1,.2,.3]),('C01',1.5,[.1,.4,.8]),
                                ('C02',1.5,[.1,.4,.8]),('C02',1.51,[.1,.4,.8])]:
            c=p.snapshot(cfg,1,depth,0,'plane')
            a=c['nodes'][0]['epc']
            readings=[dict(t=t,epc=a,rssi=12,temperature=22,antenna=1) for t in times]
            runs.append(dict(id=len(runs)+1,status='COMPLETE',conditions=c,result=summarize(c,readings,[],1)))
        other=copy.deepcopy(runs[-1]);other['id']=10
        other['conditions']['settings']['temperature_gap_s']=.25
        runs.append(other)
        profiles=build_spatial_profiles(runs,{1:{'epcs':{c['nodes'][1]['epc']},'queries':{1:3}}},p.geometry.to_dict())
        self.assertEqual(len(profiles),2)
        data=profiles[0]
        self.assertEqual([l['distance_m'] for l in data['layers'][:2]],[1.5,1.51])
        self.assertTrue(data['layers'][2]['planned'])
        self.assertAlmostEqual(data['cells']['C01']['0:A1']['temp_gap'],.7)
        self.assertEqual(data['cells']['C01']['0:A1']['tested'],2)
        self.assertEqual(data['cells']['C01']['0:B1']['temp_status'],'NO_VALID_TEMP')
        self.assertNotIn('1:A1',data['cells']['C01'])
        self.assertEqual(data['antenna_queries']['C01'][1],3)

    def test_coordinates_and_binding_order(self):
        g=Geometry();n=g.nodes();self.assertEqual([r['node'] for r in n[:7]],['A1','B1','C1','A2','B2','C2','A3']);self.assertEqual(len(n),15);self.assertAlmostEqual(n[0]['x_m'],-.3);self.assertAlmostEqual(n[0]['z_m'],1.4);self.assertEqual(g.distances(),[1.5,1.75,2,2.25,2.5])
    def test_single_plane(self):self.assertEqual(Geometry(planes=1,step_m=0).validate().distances(),[1.5])
    def test_invalid_geometry(self):
        for kw in [dict(rows=0),dict(planes=2,step_m=0),dict(center_height_m=.1),dict(first_distance_m=float('nan'))]:
            with self.assertRaises(ValueError):Geometry(**kw).validate()
    def test_duplicate_epc(self):
        p=fixture()
        with self.assertRaises(ValueError):p.bind('B1',p.data['bindings']['A1'])
    def test_binding_file_does_not_replace_distance_plan(self):
        p=Project();p.data['geometry']=Geometry(columns=4,rows=6,first_distance_m=1,planes=4,step_m=.5).to_dict()
        saved=Geometry(columns=4,rows=6,first_distance_m=1.5,planes=5,step_m=.25).to_dict()
        bindings={n['node']:f'E282403D{i:016X}' for i,n in enumerate(Geometry(**saved).nodes())}
        loaded=p.with_bindings({'geometry':saved,'bindings':bindings})
        self.assertEqual(loaded.geometry.distances(),[1,1.5,2,2.5])
        self.assertEqual(len(loaded.data['bindings']),24)
    def test_geometry_spacing_and_distance_changes_keep_bindings(self):
        p=Project();p.data['geometry']=Geometry(columns=4,rows=6).to_dict()
        p.data['bindings']={n['node']:f'E282403D{i:016X}' for i,n in enumerate(p.geometry.nodes())}
        before=copy.deepcopy(p.data['bindings'])
        changed=Geometry(columns=4,rows=6,horizontal_m=.4,vertical_m=.25,center_height_m=1.57,
                         lateral_m=.1,first_distance_m=1,planes=4,step_m=.25)
        self.assertFalse(p.replace_geometry(changed))
        self.assertEqual(p.data['bindings'],before)
        self.assertEqual(p.geometry.distances(),[1,1.25,1.5,1.75])
    def test_geometry_row_or_column_change_requires_rebinding(self):
        p=fixture();before=copy.deepcopy(p.data['bindings'])
        with self.assertRaises(ValueError):p.replace_geometry(Geometry(columns=3,rows=1))
        self.assertEqual(p.data['bindings'],before)
        self.assertTrue(p.replace_geometry(Geometry(columns=3,rows=1),clear_bindings=True))
        self.assertEqual(p.data['bindings'],{})
    def test_sparse_grid_uses_only_the_39_active_points_for_one_run(self):
        g=Geometry(columns=7,rows=11,horizontal_m=.15,vertical_m=.10)
        nodes=g.nodes()
        empty=[n['node'] for n in nodes if n['row']%2!=n['column']%2]
        bindings={n['node']:f'E282403D{i:016X}' for i,n in enumerate(nodes) if n['node'] not in empty}
        unbound=bindings.pop('B2')
        p=fixture().with_bindings(dict(geometry=g.to_dict(),bindings=bindings,empty_nodes=empty))
        self.assertEqual(len(p.empty_nodes),38)
        with self.assertRaisesRegex(ValueError,'完成全部标签绑定'):
            p.snapshot('C01',1,1.5,0,'plane')
        p.bind('B2',unbound)
        with self.assertRaisesRegex(ValueError,'空位不能绑定标签'):
            p.bind('B1','AABBCCDD')
        p=fixture().with_bindings(json.loads(json.dumps(p.binding_document())))
        self.assertEqual(p.empty_nodes,frozenset(empty))
        c=p.snapshot('C01',1,1.5,0,'plane')
        self.assertEqual(len(c['nodes']),39)
        self.assertEqual([(n['x_m'],n['z_m']) for n in c['nodes'] if n['node']=='B2'],[(-.30,1.4)])
        readings=[dict(epc=n['epc'],t=t,rssi=12,temperature=22,antenna=1)
                  for n in c['nodes'] if n['node']!='B2' for t in (.1,.2,.3)]
        result=summarize(c,readings,[],1)
        self.assertEqual(len(result['tags']),39)
        self.assertNotIn('B1',result['tags'])
        self.assertEqual(result['tags']['B2']['reads'],0)
        self.assertAlmostEqual(result['qualified_tag_rate'],38/39)
        profile=build_spatial_profiles([dict(id=1,status='COMPLETE',conditions=c,result=result)],{},g.to_dict())[0]
        self.assertEqual(len(profile['nodes']),39)
        self.assertNotIn('0:B1',profile['cells']['C01'])

    def test_empty_positions_remain_distinct_from_unbound_positions(self):
        p=fixture()
        with self.assertRaisesRegex(ValueError,'请先解绑'):
            p.set_node_empty('A1',True)
        p.data['bindings'].pop('A1')
        p.set_node_empty('A1',True)
        self.assertEqual([n['node'] for n in p.snapshot('C01',1,1.5,0,'plane')['nodes']],['B1'])
        p.replace_geometry(Geometry(columns=2,rows=1,horizontal_m=.45))
        self.assertEqual(p.empty_nodes,{'A1'})
        with self.assertRaisesRegex(ValueError,'重新设置空位'):
            p.replace_geometry(Geometry(columns=3,rows=1))
        for invalid in (['A1','A1'],['C2'],['B1'],['A1','B1'],None):
            with self.assertRaises(ValueError):
                p.with_bindings(dict(p.binding_document(),empty_nodes=invalid))
        p.set_node_empty('A1',False)
        with self.assertRaisesRegex(ValueError,'完成全部标签绑定'):
            p.snapshot('C01',1,1.5,0,'plane')
        self.assertFalse(p.with_bindings(p.binding_document()).empty_nodes)
        p.set_node_empty('A1',True)
        p.replace_geometry(Geometry(columns=3,rows=1),clear_bindings=True)
        self.assertFalse(p.empty_nodes)
        self.assertFalse(p.data['bindings'])
    def test_physical_labels_keep_coordinates_and_binding_file_order(self):
        geometry=Geometry(columns=3,rows=3,horizontal_m=.15,vertical_m=.10).to_dict()
        labels={'C3':'B2','B2':'E1','A3':'A2','C1':'B1','A1':'A1'}
        empty=['B1','A2','C2','B3']
        bindings={'B2':'E282403D0000000000000005','A2':'E282403D0000000000000004',
                  'B1':'E282403D0000000000000002','A1':'E282403D0000000000000001'}
        p=fixture().with_bindings(dict(geometry=geometry,bindings=bindings,node_labels=labels,empty_slots=empty))
        self.assertEqual([n['node'] for n in p.active_nodes()],['A1','B1','E1','A2','B2'])
        self.assertEqual(p.empty_nodes,set(empty))
        with self.assertRaisesRegex(ValueError,'标签编号重复'):
            p.set_node_empty('B1',False)
        self.assertEqual(p.empty_nodes,set(empty))
        with self.assertRaisesRegex(ValueError,'标签编号不能重复'):
            p.with_bindings(dict(p.binding_document(),node_labels=dict(labels,B2='B1')))
        p.bind('E1','E282403D0000000000000003')
        p.bind('B1',bindings['B1'])
        saved=p.binding_document()
        self.assertEqual(list(saved['bindings']),['A1','B1','E1','A2','B2'])
        self.assertEqual(list(saved['node_labels']),['A1','C1','B2','A3','C3'])
        self.assertEqual(saved['empty_slots'],empty)
        persisted=p.with_bindings(json.loads(json.dumps(saved)))
        c=persisted.snapshot('C01',1,1.5,0,'plane')
        self.assertEqual([(n['node'],n['slot'],n['x_m'],n['z_m']) for n in c['nodes']],
                         [('A1','A1',-.15,1.1),('B1','C1',.15,1.1),('E1','B2',0.,1.),
                          ('A2','A3',-.15,.9),('B2','C3',.15,.9)])
        self.assertEqual([n['epc'] for n in c['nodes'] if n['node']=='B1'],[bindings['B1']])
    def test_missing_node(self):
        p=fixture();p.data['bindings']['C4']='AABBCCDD'
        with self.assertRaises(ValueError):p.validate()
    def test_immutable_snapshot(self):
        p=fixture();c=p.snapshot('C01',1,1.5,0,'plane');p.data['configurations'][0]['antennas'][0]['z_m']=2;p.data['settings']['rssi_threshold']=20;self.assertEqual(c['config']['antennas'][0]['z_m'],1);self.assertEqual(c['settings']['rssi_threshold'],10)
    def test_rssi_survives_missing_temperature(self):
        p=fixture();c=p.snapshot('C01',1,1.5,0,'plane');e=c['nodes'][0]['epc'];rows=[dict(t=t,epc=e,rssi=20,temperature=None,antenna=1) for t in [.1,.2,.3]];ps=[dict(start_s=0,end_s=.4,antenna=1,epcs=[e],sensor_epcs=[e])];r=summarize(c,rows,ps,1);self.assertEqual(r['tags']['A1']['reads'],3);self.assertEqual(r['tags']['A1']['temperature_valid_reads'],0)
    def test_empty_reads(self):
        c=fixture().snapshot('C01',1,1.5,0,'plane');m=summarize(c,[],[dict(start_s=.1,end_s=.2,antenna=1,epcs=[],sensor_epcs=[])],2)['tags']['A1'];self.assertEqual(m['max_no_read_s'],2);self.assertEqual(m['poll_read_rate'],0);self.assertIsNone(m['rssi_mean'])
    def test_plane_temperature_timeouts_use_valid_temperatures_and_include_boundaries(self):
        c=fixture().snapshot('C01',1,1.5,0,'plane')
        c['settings']['temperature_min_reads']=3
        a,b=[n['epc'] for n in c['nodes']]
        rows=[dict(t=t,epc=a,rssi=12,temperature=temp,antenna=1)
              for t,temp in [(3,24.5),(3.5,24.5),(4,24.5),(6,None),(6.5,None)]]
        polls=[dict(start_s=6.5,end_s=6.8,antenna=1,epcs=[a],sensor_epcs=[])]
        result=summarize(c,rows,polls,7)
        first=result['tags']['A1']['temperature_stability']
        self.assertEqual(first['state'],'TEMP_VALUE_MISSING')
        self.assertEqual(first['first_s'],3)
        self.assertEqual(first['p95_s'],.5)
        self.assertEqual(first['max_gap_s'],3)
        self.assertEqual(first['timeout_count'],2)
        self.assertEqual(first['stddev_c'],0)
        self.assertEqual(first['status'],'FAIL')
        self.assertEqual(result['tags']['A1']['max_no_read_s'],3)
        missing=result['tags']['B1']['temperature_stability']
        self.assertEqual(missing['state'],'TEMP_TAG_MISSING')
        self.assertEqual(missing['status'],'NO_VALID_TEMP')
        self.assertEqual(missing['max_gap_s'],7)
        self.assertEqual(missing['timeout_count'],1)
        self.assertIsNone(missing['first_s'])
    def test_plane_temperature_status_and_export_are_separate_from_rssi(self):
        p=fixture()
        c=p.snapshot('C01',1,1.5,0,'plane')
        c['settings'].update(temperature_min_reads=3,rssi_threshold=20)
        a,b=[n['epc'] for n in c['nodes']]
        rows=[dict(t=t,epc=epc,rssi=rssi,temperature=24.5,antenna=1)
              for t,epc,rssi in [(.1,a,12),(.3,a,12),(.5,a,12),(.7,a,31),(.2,b,12)]]
        result=summarize(c,rows,[],1)
        self.assertEqual(result['result'],'FAIL')
        self.assertEqual(result['temperature_pass_count'],1)
        self.assertEqual(result['tags']['B1']['temperature_stability']['status'],'INSUFFICIENT')
        with tempfile.TemporaryDirectory() as folder:
            session=Session(folder,p.data,True)
            try:
                run=session.start(c)
                for row in rows:
                    session.reading(run,row['t'],row['antenna'],row['epc'],row['rssi'],row['temperature'])
                session.finish(run,1,'COMPLETE',result)
                session.export()
                path=Path(folder)/'plane_temperature_results.csv'
                with path.open(encoding='utf-8-sig') as file:
                    import csv
                    exported=list(csv.DictReader(file))
                self.assertEqual([row['temperature_status'] for row in exported],['PASS','INSUFFICIENT'])
                report=generate(session,p.data).read_text()
                payload=json.JSONDecoder().raw_decode(report.split('const DATA=',1)[1])[0]
                self.assertEqual(payload['plane_temperature'][str(run)][a],[[.1,24.5],[.3,24.5],[.5,24.5]])
            finally:
                session.close()
    def test_legacy_plane_snapshot_can_be_summarized_without_temperature_thresholds(self):
        c=fixture().snapshot('C01',1,1.5,0,'plane')
        for key in ['temperature_min_reads','temperature_p95_s','temperature_gap_s']:
            del c['settings'][key]
        result=summarize(c,[],[],1)
        self.assertNotIn('temperature_pass_count',result)
        self.assertNotIn('temperature_stability',result['tags']['A1'])
    def test_long_gap_resets_cooling_confirmation(self):
        rr=[dict(t=t,rssi=12,temperature=29.4) for t in [0,.9,1.0]];m=cooling_crossing(rr,30,0,fixture().settings,2);self.assertAlmostEqual(m['first_cross_s'],.9);self.assertAlmostEqual(m['confirmed_s'],1)
    def test_bad_rssi_resets_confirmation(self):
        rr=[dict(t=0,rssi=12,temperature=29.4),dict(t=.1,rssi=20,temperature=29.4),dict(t=.2,rssi=12,temperature=29.4)];self.assertIsNone(cooling_crossing(rr,30,0,fixture().settings,1)['confirmed_s'])
    def test_environment_and_absent_baseline(self):
        c=fixture().snapshot('C01',1,1.5,0,'cooling',environment_c=25);m=summarize(c,[],[],2,[dict(t=1,kind='SPRAY_START',data={'baselines':{'A1':30}}),dict(t=1.5,kind='SPRAY_END',data={})]);self.assertEqual(m['tags']['B1']['cooling_status'],'NO_BASELINE');self.assertEqual(m['tags']['A1']['cooling_status'],'NOT_CONFIRMED');self.assertEqual(m['environment_c'],25);self.assertEqual(m['reference_status'],'NO_REFERENCE')
    def test_invalid_speed(self):self.assertEqual(summarize(fixture().snapshot('C01',1,2,0,'dynamic'),[],[],1)['result'],'INVALID')
    def test_cancelled_not_counted(self):
        c=fixture().snapshot('C01',1,1.5,0,'plane');self.assertEqual(aggregate([dict(status='CANCELLED',conditions=c,result=summarize(c,[],[],1))]),[])
    def test_resume_preserves_data(self):
        with tempfile.TemporaryDirectory() as d:
            p=fixture();s=Session(d,p.data,True);i=s.start(p.snapshot('C01',1,1.5,0,'plane'));s.reading(i,.1,1,p.data['bindings']['A1'],12,30);s.close();s=Session(d);self.assertEqual(s.runs()[0]['status'],'INTERRUPTED');self.assertEqual(len(s.readings(i)),1);s.close()
    def test_exports_and_offline_html(self):
        with tempfile.TemporaryDirectory() as d:
            p=fixture();s=Session(d,p.data,True);c=p.snapshot('C01',1,1.5,0,'plane');i=s.start(c);s.finish(i,1,'COMPLETE',summarize(c,[],[],1));s.export();text=generate(s,p.data).read_text();self.assertIn('toDataURL',text);self.assertIn('估计结果',text);self.assertNotIn('<script src=',text);self.assertNotIn('__DATA__',text);self.assertTrue((Path(d)/'raw_readings.csv').is_file());self.assertEqual(json.loads((Path(d)/'runs.json').read_text())[0]['conditions']['nodes'][0]['epc'],p.data['bindings']['A1']);s.close()

class ConfigurationTests(unittest.TestCase):
    def test_incomplete_single_ports_prevent_minimum_claim(self):
        from analysis import minimum_configurations
        rows=[dict(mode='plane',config_id='C02',distance_m=2,angle_deg=0,target_speed_mps=None,status='PASS',antenna_count=2,pass_rate=1,ports=[1,2])]
        m=minimum_configurations(rows)[0];self.assertEqual(m['status'],'PROVISIONAL');self.assertEqual(m['missing'],['1','2','3'])
    def test_single_antenna_is_lower_bound(self):
        from analysis import minimum_configurations
        rows=[dict(mode='plane',config_id='C01',distance_m=2,angle_deg=0,target_speed_mps=None,status='PASS',antenna_count=1,pass_rate=1,ports=[1])]
        self.assertEqual(minimum_configurations(rows)[0]['antennas'],1)

    def test_limits_exclude_failed_and_insufficient_conditions(self):
        from analysis import tested_limits
        rows=[dict(mode='dynamic',config_id='C01',angle_deg=0,distance_m=2,target_speed_mps=v,status=status) for v,status in [(.2,'PASS'),(.4,'PASS'),(.6,'FAIL'),(.8,'INSUFFICIENT')]]
        m=tested_limits(rows)[0];self.assertEqual(m['highest_passing_tested_target_speed_mps'],.4)

    def test_partial_baseline_policy_frozen(self):
        p=fixture();c=p.snapshot('C01',1,1.5,0,'cooling');self.assertEqual(c['baseline_policy'],'allow')

    def test_session_rejects_concurrent_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            s=Session(d)
            try:
                with self.assertRaises(ValueError):Session(d)
            finally:s.close()
            s=Session(d);s.close()

    def test_spatial_statuses_keep_unread_and_insufficient_distinct(self):
        p=fixture();c=p.snapshot('C01',1,1.5,0,'plane');e=c['nodes'][0]['epc']
        r=summarize(c,[dict(t=.1,epc=e,rssi=12,temperature=None,antenna=1)],[],1)
        rows=aggregate([dict(status='COMPLETE',conditions=c,result=r)])
        self.assertEqual([x['status'] for x in rows],['INSUFFICIENT','UNREAD'])


class ReaderTests(unittest.TestCase):
    def test_selected_port_and_rssi_without_calibration(self):
        from reader import ReaderWorker
        q=queue.Queue();w=ReaderWorker('TEST',set(),True,1,q,[2]);seen=[]
        class Port:
            def __init__(self,**kw):pass
            def reset_input_buffer(self):pass
            def reset_output_buffer(self):pass
            def close(self):pass
        epc='E282403D0000000000000001'
        def acquire(*a,**kw):
            w.stop_requested.set()
            return {},types.SimpleNamespace(tag_response_count=1,data={epc:bytes([0,0,0,12,0,0])}),0,[]
        core=types.SimpleNamespace(RFID_BAUDRATE=115200,CALIBRATION_STARTUP_ATTEMPTS=1,
            initialize_reader=lambda p:True,configure_sensor_select=lambda p:True,
            acquire_calibrations=lambda *a:(types.SimpleNamespace(tag_response_count=0,data={}),0),acquire_temperatures=acquire)
        w._activate_antenna=lambda core,p,ant:seen.append(ant) or True
        w._detect_temperatures=lambda *args:None
        with patch.dict(sys.modules,{'serial':types.SimpleNamespace(Serial=Port),'aaa_core':core}):w.run()
        events=list(q.queue);read=next(e for e in events if e['type']=='readings')
        self.assertEqual(read['antenna'],2);self.assertEqual(read['readings'][epc],{'rssi':12,'temperature':None})
        self.assertEqual(w.active_antennas,[2]);self.assertEqual(seen,[1,2,3,2])
        self.assertEqual(next(e for e in events if e['type']=='poll')['sensor_epcs'],[epc])


if __name__=='__main__':unittest.main()

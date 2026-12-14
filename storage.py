"""Durable run journal and portable exports. Every run owns frozen conditions."""
import csv,json,sqlite3,os,time,re
from pathlib import Path
from datetime import datetime
from vehicle import align_speed


def json_filename(path):
    """Keep .json as the final suffix, including names such as bindings.json(4x6)."""
    p=Path(path)
    if p.suffix.lower()=='.json':return p
    match=re.search(r'\.json(?=$|[^a-z0-9_])',p.name,re.I)
    name=p.name[:match.start()]+p.name[match.end():] if match else p.name
    return p.with_name(name+'.json')


def atomic_json(path,data):
    path=Path(path);tmp=path.with_suffix(path.suffix+'.tmp')
    with tmp.open('w',encoding='utf-8') as f:
        json.dump(data,f,ensure_ascii=False,indent=2,allow_nan=False);f.flush();os.fsync(f.fileno())
    os.replace(tmp,path)


class Session:
    def __init__(self,path,project=None,demo=False):
        self.path=Path(path);self.path.mkdir(parents=True,exist_ok=True)
        self.lock=(self.path/'session.lock').open('a+b')
        try:
            if os.name=='nt':
                import msvcrt
                self.lock.write(b'0');self.lock.flush();self.lock.seek(0);msvcrt.locking(self.lock.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.lock.close();raise ValueError('该实验目录正在另一个程序窗口中使用，请先关闭那个窗口')
        self.db=sqlite3.connect(self.path/'session.sqlite3')
        self.db.row_factory=sqlite3.Row
        self.db.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY,start_epoch REAL,end_s REAL,status TEXT,conditions TEXT,result TEXT);
        CREATE TABLE IF NOT EXISTS readings(id INTEGER PRIMARY KEY,run_id INTEGER,t REAL,antenna INTEGER,epc TEXT,rssi REAL,temperature REAL);
        CREATE TABLE IF NOT EXISTS polls(id INTEGER PRIMARY KEY,run_id INTEGER,start_s REAL,end_s REAL,antenna INTEGER,epcs TEXT,sensor_epcs TEXT);
        CREATE TABLE IF NOT EXISTS vehicle_speeds(id INTEGER PRIMARY KEY,run_id INTEGER NOT NULL,t REAL NOT NULL,speed_mps REAL NOT NULL,stationary INTEGER NOT NULL,driver_control INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS vehicle_speeds_run_time ON vehicle_speeds(run_id,t);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,run_id INTEGER,t REAL,kind TEXT,data TEXT);
        ''')
        # A vanished process cannot resume an in-flight physical experiment.
        self.db.execute("UPDATE runs SET status='INTERRUPTED' WHERE status='RUNNING'");self.db.commit()
        meta=self.path/'metadata.json'
        if meta.exists():self.metadata=json.loads(meta.read_text(encoding='utf-8'))
        else:
            self.metadata=dict(schema_version=1,demo=bool(demo),created_at=datetime.now().astimezone().isoformat(),project=project)
            atomic_json(meta,self.metadata)
    def save_project(self,project):atomic_json(self.path/'project.json',project)
    def start(self,conditions):
        epoch=time.time()
        cur=self.db.execute('INSERT INTO runs(start_epoch,status,conditions) VALUES(?,?,?)',(epoch,'RUNNING',json.dumps(conditions,ensure_ascii=False)))
        self.db.commit();return cur.lastrowid
    def reading(self,run_id,t,ant,epc,rssi,temp):
        self.db.execute('INSERT INTO readings(run_id,t,antenna,epc,rssi,temperature) VALUES(?,?,?,?,?,?)',(run_id,t,ant,epc,rssi,temp));self.db.commit()
    def poll(self,run_id,p):
        self.db.execute('INSERT INTO polls(run_id,start_s,end_s,antenna,epcs,sensor_epcs) VALUES(?,?,?,?,?,?)',
                        (run_id,p['start_s'],p['end_s'],p['antenna'],json.dumps(p['epcs']),json.dumps(p.get('sensor_epcs',p['epcs']))));self.db.commit()
    def vehicle_speed(self, run_id, t, speed_mps, stationary, driver_control):
        self.db.execute(
            'INSERT INTO vehicle_speeds(run_id,t,speed_mps,stationary,driver_control) VALUES(?,?,?,?,?)',
            (run_id,t,speed_mps,stationary,driver_control))
        self.db.commit()

    def vehicle_speeds(self, run_id):
        return [dict(row) for row in self.db.execute(
            'SELECT t,speed_mps,stationary,driver_control FROM vehicle_speeds WHERE run_id=? ORDER BY t,id',
            (run_id,))]

    def event(self,run_id,t,kind,data=None):
        self.db.execute('INSERT INTO events(run_id,t,kind,data) VALUES(?,?,?,?)',(run_id,t,kind,json.dumps(data,ensure_ascii=False)));self.db.commit()
    def finish(self,run_id,duration,status,result):
        self.db.execute('UPDATE runs SET end_s=?,status=?,result=? WHERE id=?',(duration,status,json.dumps(result,ensure_ascii=False,allow_nan=False),run_id));self.db.commit()
    def runs(self):
        result=[]
        for r in self.db.execute('SELECT * FROM runs ORDER BY id'):
            d=dict(r);d['conditions']=json.loads(d['conditions']);d['result']=json.loads(d['result']) if d['result'] else None;result.append(d)
        return result
    def readings(self,run_id):return [dict(r) for r in self.db.execute('SELECT * FROM readings WHERE run_id=? ORDER BY t,id',(run_id,))]
    def polls(self,run_id):
        out=[]
        for r in self.db.execute('SELECT * FROM polls WHERE run_id=? ORDER BY end_s,id',(run_id,)):
            r=dict(r);r['epcs']=json.loads(r['epcs']);r['sensor_epcs']=json.loads(r['sensor_epcs']);out.append(r)
        return out
    def events(self,run_id):
        return [dict(r, data=json.loads(r['data'])) for r in self.db.execute('SELECT * FROM events WHERE run_id=? ORDER BY t,id',(run_id,))]
    def session_events(self):
        return [dict(row,data=json.loads(row['data'])) for row in self.db.execute(
            'SELECT * FROM events WHERE run_id IS NULL ORDER BY id')]

    def export(self):
        runs=self.runs()
        context=['mode','config_id','plane','planned_distance_m','actual_distance_m','angle_deg','rotation_axis','environment_c','demo']
        def ctx(run):
            c=run['conditions'];return dict(mode=c['mode'],config_id=c['config']['id'],plane=c['plane'],planned_distance_m=c['planned_distance_m'],
                actual_distance_m=c['actual_distance_m'],angle_deg=c['angle_deg'],rotation_axis=c['rotation_axis'],environment_c=c.get('environment_c'),demo=self.metadata['demo'])
        raw=[];polls=[];summary=[];temperatures=[];speeds=[]
        events=[dict(event,demo=self.metadata['demo'],data=json.dumps(event['data'],ensure_ascii=False))
                for event in self.session_events()]
        has_vehicle=any(r['conditions'].get('vehicle') for r in runs)
        for r in runs:
            c=r['conditions'];positions={n['epc']:n for n in c['nodes']}
            readings=self.readings(r['id'])
            vehicle=c.get('vehicle')
            if vehicle:
                samples=self.vehicle_speeds(r['id'])
                speeds.extend(dict(sample,run_id=r['id'],source=vehicle['source'],
                                   target_speed_mps=c['settings']['target_speed_mps'],demo=self.metadata['demo'])
                              for sample in samples)
                readings=align_speed(readings,samples,vehicle['criteria']['max_age_s'])
            for s in readings:
                n=positions.get(s['epc'],{})
                raw.append(dict(s,**ctx(r),node=n.get('node'),x_m=n.get('x_m'),y_m=n.get('y_m'),z_m=n.get('z_m'),
                    acquired_at=datetime.fromtimestamp(r['start_epoch']+s['t']).astimezone().isoformat(timespec='milliseconds')))
            for p in self.polls(r['id']):polls.append(dict(p,**ctx(r),epcs=json.dumps(p['epcs']),sensor_epcs=json.dumps(p['sensor_epcs'])))
            for e in self.events(r['id']):events.append(dict(e,**ctx(r),data=json.dumps(e['data'],ensure_ascii=False)))
            for node,m in ((r['result'] or {}).get('tags') or {}).items():
                summary.append(dict(run_id=r['id'],status=r['status'],**ctx(r),node=node,**{k:m.get(k) for k in ['reads','rssi_mean','rssi_p10','rssi_stddev','qualified','poll_read_rate','internal_gap_count','internal_gap_total_s','within_bin_stddev','max_no_read_s','temperature_valid_reads','temperature_update_hz','baseline_c','first_cross_s','confirmed_s','cooling_status']},epc=positions.get(m.get('epc'),{}).get('epc',m.get('epc')),metrics_json=json.dumps(m,ensure_ascii=False)))
                t=m.get('temperature_stability')
                if t and r['status']=='COMPLETE':
                    temperatures.append(dict(run_id=r['id'],**ctx(r),node=node,epc=m['epc'],
                        valid_reads=m['temperature_valid_reads'],first_s=t['first_s'],update_hz=t['update_hz'],
                        p95_s=t['p95_s'],max_gap_s=t['max_gap_s'],timeout_count=t['timeout_count'],
                        stddev_c=t['stddev_c'],temperature_status=t['status']))
        speed_fields=['vehicle_speed_mps','vehicle_speed_age_s','vehicle_speed_status'] if has_vehicle else []
        write_csv(self.path/'raw_readings.csv',raw,['run_id','t','antenna','epc','rssi','temperature','node','x_m','y_m','z_m','acquired_at']+context+speed_fields)
        if has_vehicle:
            write_csv(self.path/'vehicle_speed.csv',speeds,
                      ['run_id','t','speed_mps','target_speed_mps','stationary','driver_control','source','demo'])
        write_csv(self.path/'polls.csv',polls,['run_id','start_s','end_s','antenna','epcs','sensor_epcs']+context)
        write_csv(self.path/'events.csv',events,['run_id','t','kind','data']+context)
        write_csv(self.path/'tag_results.csv',summary,['run_id','status']+context+['node','epc','reads','rssi_mean','rssi_p10','rssi_stddev','qualified','poll_read_rate','internal_gap_count','internal_gap_total_s','within_bin_stddev','max_no_read_s','temperature_valid_reads','temperature_update_hz','baseline_c','first_cross_s','confirmed_s','cooling_status','metrics_json'])
        if temperatures:
            write_csv(self.path/'plane_temperature_results.csv',temperatures,['run_id']+context+[
                'node','epc','valid_reads','first_s','update_hz','p95_s','max_gap_s','timeout_count','stddev_c','temperature_status'])
        atomic_json(self.path/'runs.json',runs)
        self.db.execute('PRAGMA wal_checkpoint(PASSIVE)')
    def close(self):
        try:self.db.close()
        finally:self.lock.close()


def write_csv(path,rows,fields=None):
    fields=fields or list(dict.fromkeys(k for r in rows for k in r)) or ['no_data']
    with Path(path).open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore');w.writeheader();w.writerows(rows)

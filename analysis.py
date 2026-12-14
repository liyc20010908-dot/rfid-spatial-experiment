"""Metrics do not infer physical accuracy from RSSI or invent absent readings."""
from vehicle import speed_evidence
import math,statistics,json
from collections import defaultdict
from continuity import continuity_metrics


def finite(x):return x is not None and isinstance(x,(int,float)) and math.isfinite(x)
def temp_valid(r,s):
    return finite(r.get('temperature')) and s['temperature_low']<=r['temperature']<=s['temperature_high'] and finite(r.get('rssi')) and s['temp_rssi_low']<=r['rssi']<=s['temp_rssi_high']
def percentile(v,p):
    if not v:return None
    v=sorted(v);x=(len(v)-1)*p;lo=int(x);hi=min(lo+1,len(v)-1);return v[lo]*(hi-x)+v[hi]*(x-lo) if hi!=lo else v[lo]


def temperature_stability(valid, last_seen_s, duration, settings):
    times = sorted(row['t'] for row in valid)
    intervals = sorted(b-a for a,b in zip(times,times[1:]))
    p95 = intervals[math.ceil(.95*len(intervals))-1] if intervals else None
    age = max(0.,duration-times[-1]) if times else duration
    gaps = [times[0], *intervals, age] if times else [duration]
    longest = max(gaps)
    timeout = age > settings['temperature_gap_s']
    if timeout:
        state = 'TEMP_VALUE_MISSING' if last_seen_s is not None and duration-last_seen_s <= settings['temperature_gap_s'] else 'TEMP_TAG_MISSING'
    else:
        state = 'CURRENT' if times else 'WAITING'
    if not times:
        qualification = 'NO_VALID_TEMP'
    elif len(times) < settings['temperature_min_reads']:
        qualification = 'INSUFFICIENT'
    else:
        qualification = 'PASS' if p95 <= settings['temperature_p95_s'] and longest <= settings['temperature_gap_s'] else 'FAIL'
    last = max(valid,key=lambda row:row['t']) if valid else None
    return dict(
        first_s=times[0] if times else None, age_s=age, last_c=last['temperature'] if last else None,
        update_hz=len(times)/duration if duration else None, p95_s=p95, max_gap_s=longest,
        timeout_count=sum(gap > settings['temperature_gap_s'] for gap in gaps),
        stddev_c=statistics.stdev(row['temperature'] for row in valid) if len(valid)>1 else None,
        state=state, status=qualification,
    )


def cooling_crossing(records,baseline,spray_t,settings,end_t):
    count=0;first=None;last=None;target=baseline-settings['target_drop_c']
    for r in sorted(records,key=lambda x:x['t']):
        t=r['t']
        if t<spray_t or t>end_t:continue
        if not temp_valid(r,settings):count=0;first=None;last=None;continue
        if last is not None and t-last>settings['gap_s']:count=0;first=None
        last=t
        if r['temperature']<=target:
            if count==0:first=t
            count+=1
            if count>=settings['confirm_count']:return dict(first_cross_s=first-spray_t,confirmed_s=t-spray_t,target_c=target)
        else:count=0;first=None
    return dict(first_cross_s=None,confirmed_s=None,target_c=target)


def summarize(conditions,readings,polls,duration,events=(),vehicle_samples=()):
    s=conditions['settings'];mode=conditions['mode'];tags={}
    readings=[r for r in readings if 0<=r['t']<=duration]
    by=defaultdict(list)
    for r in readings:by[r['epc']].append(r)
    has_temperature_stability = mode=='plane' and 'temperature_gap_s' in s
    last_seen = {}
    if has_temperature_stability:
        for poll in polls:
            if 0 <= poll['end_s'] <= duration:
                for epc in poll['epcs']:
                    last_seen[epc] = max(poll['end_s'],last_seen.get(epc,0.))
    spray=next((e for e in events if e['kind']=='SPRAY_START'),None)
    spray_end=next((e['t'] for e in events if e['kind']=='SPRAY_END'),None)
    for n in conditions['nodes']:
        rows=by[n['epc']];sensor=[r for r in rows if finite(r.get('rssi')) and 1<=r['rssi']<=31]
        values=[r['rssi'] for r in sensor];strong=sum(v>=s['rssi_threshold'] for v in values)
        ps=[dict(p,hit=n['epc'] in p['sensor_epcs']) for p in polls]
        timing=continuity_metrics([dict(r,elapsed_s=r['t']) for r in sensor],ps,max(duration,.000001),s['gap_s'])
        valid_temp=[r for r in rows if temp_valid(r,s)]
        std=statistics.stdev(values) if len(values)>=2 else None
        qualified=bool(len(values)>=s['min_reads'] and statistics.fmean(values)>=s['rssi_threshold'] and std is not None and std<=s['static_max_std']) if mode=='plane' else strong>=s['min_reads']
        m=dict(epc=n['epc'],reads=len(values),strong_reads=strong,rssi_mean=statistics.fmean(values) if values else None,
               rssi_p10=percentile(values,.1),rssi_stddev=std,qualified=qualified,temperature_valid_reads=len(valid_temp),
               temperature_update_hz=len(valid_temp)/duration if duration>0 else None,**{k:v for k,v in timing.items() if k!='trace'})
        if has_temperature_stability:
            seen = max((row['t'] for row in rows),default=last_seen.get(n['epc']))
            poll_seen = last_seen.get(n['epc'])
            if poll_seen is not None and (seen is None or poll_seen > seen):
                seen = poll_seen
            m['temperature_stability'] = temperature_stability(valid_temp,seen,duration,s)
        m['per_antenna']={}
        for port in [a['port'] for a in conditions['config']['antennas']]:
            vv=[r['rssi'] for r in sensor if r['antenna']==port]
            m['per_antenna'][str(port)]=dict(reads=len(vv),mean=statistics.fmean(vv) if vv else None,stddev=statistics.stdev(vv) if len(vv)>=2 else None)
        if mode=='cooling':
            baseline=(spray or {}).get('data',{}).get('baselines',{}).get(n['node'])
            m['baseline_c']=baseline
            if baseline is not None and spray:
                finish=min(duration,(spray_end if spray_end is not None else spray['t']+s['spray_s'])+s['observe_s'])
                m.update(cooling_crossing(rows,baseline,spray['t'],s,finish))
                m['cooling_status']='CONFIRMED' if m['confirmed_s'] is not None else 'NOT_CONFIRMED'
                post=[r['temperature'] for r in valid_temp if spray['t']<=r['t']<=finish]
                m['max_observed_drop_c']=baseline-min(post) if post else None
                m['spray_duration_s']=spray_end-spray['t'] if spray_end is not None else None
            else:m.update(cooling_status='NO_BASELINE',first_cross_s=None,confirmed_s=None)
            m['reference_status']='NO_REFERENCE' if not conditions.get('reference') else 'CURVE_ONLY'
        tags[n['node']]=m
    rate=sum(v['qualified'] for v in tags.values())/len(tags) if tags else 0
    result='PASS' if rate+1e-12>=s['required_tag_rate'] else 'FAIL'
    speed_metrics={}
    actual_speed=None
    if mode=='dynamic':
        manual_speed=s['track_m']/duration if duration>0 else None
        target=s['target_speed_mps']
        vehicle=conditions.get('vehicle')
        if vehicle:
            speed_metrics=speed_evidence(vehicle_samples,target,duration,vehicle['criteria'])
            actual_speed=speed_metrics['vehicle_mean_mps']
            speed_valid=speed_metrics['vehicle_speed_valid']
        else:
            actual_speed=manual_speed
            speed_valid=actual_speed is not None and abs(actual_speed-target)/target*100<=s['speed_tolerance_pct']
        speed_metrics.update(manual_speed_mps=manual_speed,speed_valid=speed_valid,rfid_result=result,
                             speed_source=vehicle['source'] if vehicle else 'manual_timing')
        if not speed_valid:result='INVALID'
    if mode=='cooling':result='RECORDED' if spray else 'NO_SPRAY'
    summary = dict(tags=tags,result=result,qualified_tag_rate=rate,actual_speed_mps=actual_speed,duration_s=duration,
                   environment_c=conditions.get('environment_c'),reference_status='NO_REFERENCE' if not conditions.get('reference') else 'CURVE_ONLY',**speed_metrics)
    if has_temperature_stability:
        summary['temperature_pass_count'] = sum(m['temperature_stability']['status']=='PASS' for m in tags.values())
    return summary


def aggregate(runs):
    """Aggregate per-node repeated observations; missing is not zero."""
    groups=defaultdict(list)
    for run in runs:
        if run['status']!='COMPLETE' or not run['result'] or run['conditions']['mode']!='plane':continue
        c=run['conditions']
        for n in c['nodes']:
            key=(c['config']['id'],c['plane'],c['actual_distance_m'],c['angle_deg'],n['node'])
            groups[key].append((run,n,run['result']['tags'][n['node']]))
    rows=[]
    for (cfg,plane,distance,angle,node),items in groups.items():
        s=items[0][0]['conditions']['settings'];n=items[0][1]
        means=[m['rssi_mean'] for _,_,m in items if m['rssi_mean'] is not None]
        enough=sum(m['reads']>=s['min_reads'] for _,_,m in items)
        status='UNREAD' if not means else ('INSUFFICIENT' if enough<s['repeats'] else 'MEASURED')
        rates=[m['poll_read_rate'] for _,_,m in items if m['poll_read_rate'] is not None]
        rows.append(dict(config_id=cfg,plane=plane,distance_m=distance,angle_deg=angle,node=node,epc=n['epc'],x_m=n['x_m'],y_m=distance,z_m=n['z_m'],
            status=status,repeats=len(items),sufficient_repeats=enough,required_repeats=s['repeats'],mean=statistics.fmean(means) if means else None,
            qualified_pass_rate=sum(m['qualified'] for _,_,m in items)/len(items),
            read_rate=statistics.fmean(rates) if rates else None,max_gap_s=max(m['max_no_read_s'] for _,_,m in items)))
    return rows


def condition_summaries(runs):
    groups=defaultdict(list)
    for r in runs:
        if r['status']!='COMPLETE' or not r['result'] or r['conditions']['mode']=='cooling' or r['result']['result']=='INVALID':continue
        c=r['conditions']
        speed=c['settings']['target_speed_mps'] if c['mode']=='dynamic' else None
        source=(c.get('vehicle') or {}).get('source','manual_timing') if speed is not None else None
        key=(c['mode'],c['config']['id'],c['actual_distance_m'],c['angle_deg'],speed,source)
        groups[key].append(r)
    out=[]
    for (mode,cfg,d,a,speed,source),rr in groups.items():
        s=rr[0]['conditions']['settings'];tags=[m for r in rr for m in r['result']['tags'].values()];success=sum(r['result']['result']=='PASS' for r in rr);rates=[m['poll_read_rate'] for m in tags if m['poll_read_rate'] is not None]
        out.append(dict(mode=mode,config_id=cfg,distance_m=d,angle_deg=a,target_speed_mps=speed,speed_source=source,
            ports=[a['port'] for a in rr[0]['conditions']['config']['antennas']],antenna_count=len(rr[0]['conditions']['config']['antennas']),
            trials=len(rr),required_repeats=s['repeats'],pass_rate=success/len(rr),
            mean_query_read_rate=statistics.fmean(rates) if rates else None,
            mean_tag_temperature_hz=statistics.fmean(m['temperature_update_hz'] for m in tags),
            mean_internal_gap_count=statistics.fmean(m['internal_gap_count'] for m in tags),
            mean_rssi_stddev=statistics.fmean(v) if (v:=[m['rssi_stddev'] for m in tags if m['rssi_stddev'] is not None]) else None,
            worst_gap_s=max(m['max_no_read_s'] for m in tags),
            status='INSUFFICIENT' if len(rr)<s['repeats'] else 'PASS' if success/len(rr)+1e-12>=s['required_pass_rate'] else 'FAIL'))
    return out


def minimum_configurations(summaries):
    from itertools import combinations
    groups=defaultdict(list)
    for r in summaries:
        key=(r['mode'],r['distance_m'],r['angle_deg'],r['target_speed_mps'])
        if r.get('speed_source') not in (None,'manual_timing'):
            key+= (r['speed_source'],)
        groups[key].append(r)
    result=[]
    for key,rows in groups.items():
        good=sorted([r for r in rows if r['status']=='PASS'],key=lambda r:(r['antenna_count'],-r['pass_rate']))
        if not good:result.append(dict(condition=key,status='INSUFFICIENT',config_id=None,antennas=None,missing=[]));continue
        best=good[0];missing=[]
        for size in range(1,best['antenna_count']):
            for ports in combinations((1,2,3),size):
                matching=[r for r in rows if tuple(sorted(r['ports']))==ports]
                if not matching or any(r['status']=='INSUFFICIENT' for r in matching):missing.append('+'.join(map(str,ports)))
        result.append(dict(condition=key,status='PROVISIONAL' if missing else 'VERIFIED_IN_REGISTERED_CONFIGURATIONS',
                           config_id=best['config_id'],antennas=best['antenna_count'],missing=missing))
    return result


def tested_limits(summaries):
    """Largest passing tested distance/speed, never an extrapolated limit."""
    groups=defaultdict(list)
    for r in summaries:
        key=(r['mode'],r['config_id'],r['angle_deg'],r['distance_m'] if r['mode']=='dynamic' else None,r.get('speed_source'))
        groups[key].append(r)
    out=[]
    for (mode,cfg,angle,distance,source),rows in groups.items():
        good=[r for r in rows if r['status']=='PASS']
        metric='distance_m' if mode=='plane' else 'target_speed_mps'
        out.append(dict(mode=mode,config_id=cfg,angle_deg=angle,fixed_distance_m=distance,speed_source=source,
            largest_passing_tested_distance_m=max((r[metric] for r in good),default=None) if mode=='plane' else None,
            highest_passing_tested_target_speed_mps=max((r[metric] for r in good),default=None) if mode=='dynamic' else None,
            passing_conditions=len(good),status='TESTED_ONLY' if good else 'NO_CONFIRMED_PASS'))
    return out

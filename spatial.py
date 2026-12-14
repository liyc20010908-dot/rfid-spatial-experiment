"""Comparable plane measurements for the offline spatial report."""
from collections import defaultdict
from math import isfinite
from statistics import fmean

ACQUISITION_KEYS = (
    'sample_s', 'reads_per_visit', 'repeats', 'min_reads', 'rssi_threshold',
    'static_max_std', 'required_pass_rate', 'temperature_low', 'temperature_high',
    'temp_rssi_low', 'temp_rssi_high', 'temperature_min_reads',
    'temperature_gap_s', 'temperature_p95_s',
)


def merged_report_configs(project, runs):
    """Keep historical installations available after a configuration is retired."""
    configurations = {}
    for run in runs:
        cfg = run['conditions']['config']
        configurations.setdefault(cfg['id'], cfg)
    configurations.update((cfg['id'], cfg) for cfg in project['configurations'])
    return list(configurations.values())


def summarize_position(trials, settings):
    samples = [metrics for metrics, _ in trials]
    valid_rssi = [m['rssi_mean'] for m in samples if m.get('rssi_mean') is not None]
    temps = [m['temperature_stability'] for m in samples if 'temperature_stability' in m]
    valid_temps = [t for t in temps if t.get('last_c') is not None]
    expected = settings['repeats']
    signal_usable = sum(m['reads'] >= settings['min_reads'] for m in samples)
    temp_usable = sum(t['status'] in ('PASS', 'FAIL') for t in temps)
    tag_seen = any(seen for _, seen in trials) or bool(valid_rssi or valid_temps)
    if not valid_rssi:
        signal_status = 'NO_VALID_RSSI' if tag_seen else 'UNREAD'
    else:
        signal_status = 'MEASURED' if signal_usable >= expected else 'INSUFFICIENT'
    if not temps:
        temp_status = 'NO_TEMP_STATS'
    elif not valid_temps:
        temp_status = 'NO_VALID_TEMP' if tag_seen else 'UNREAD'
    else:
        temp_status = 'MEASURED' if temp_usable >= expected else 'INSUFFICIENT'
    joint_passes = sum(m['qualified'] and m.get('temperature_stability', {}).get('status') == 'PASS'
                       for m in samples)
    return dict(
        signal_status=signal_status, temp_status=temp_status,
        rssi=fmean(valid_rssi) if valid_rssi else None,
        temp_gap=max((t['max_gap_s'] for t in temps), default=None) if valid_temps else None,
        temp_p95=max((t['p95_s'] for t in temps if t.get('p95_s') is not None), default=None),
        temp_timeouts=max((t['timeout_count'] for t in temps), default=None),
        temp_passes=sum(t['status']=='PASS' for t in temps),
        tested=len(samples), expected=expected,
        joint_pass=(signal_status == temp_status == 'MEASURED'
                    and joint_passes / len(samples) + 1e-12 >= settings['required_pass_rate']),
    )


def build_spatial_profiles(runs, poll_facts, fallback_geometry):
    """Pool equivalent experiment conditions and keep distinct measured depths separate."""
    groups = {}
    for run in runs:
        c = run['conditions']
        if run['status'] != 'COMPLETE' or not run['result'] or c['mode'] != 'plane':
            continue
        angle, rotation = c['angle_deg'], c['rotation_axis']
        settings = c['settings']
        geometry = c.get('geometry',fallback_geometry)
        nodes = sorted(c['nodes'], key=lambda n: (n['row'],n['column']))
        positions = tuple((n['node'],n['epc'],n['x_m'],n['z_m']) for n in nodes)
        signature = (angle, rotation, positions, tuple(settings.get(k) for k in ACQUISITION_KEYS))
        group = groups.get(signature)
        if group is None:
            group = groups[signature] = dict(
                angle=angle, rotation_axis=rotation,
                settings={key:settings[key] for key in ACQUISITION_KEYS if key in settings},
                geometry=geometry, nodes=[{k:v for k,v in node.items() if k!='y_m'} for node in nodes],
                layers=set(), trials=defaultdict(list), antenna_queries=defaultdict(lambda:defaultdict(int)),
            )
        plane, distance = c['plane'], round(c['actual_distance_m'],9)
        group['layers'].add((plane,distance))
        cfg_id = c['config']['id']
        facts = poll_facts.get(run['id'],{})
        tags = run['result'].get('tags',{})
        for node in nodes:
            metrics = tags.get(node['node'])
            if metrics is not None:
                group['trials'][(cfg_id,plane,distance,node['node'])].append(
                    (metrics,node['epc'] in facts.get('epcs',set())))
        for port, count in facts.get('queries',{}).items():
            group['antenna_queries'][cfg_id][port] += count

    result = []
    for index, group in enumerate(groups.values(), start=1):
        layers = group['layers']
        observed = {plane for plane,_ in layers}
        geometry = group['geometry']
        for plane in range(1,geometry['planes']+1):
            if plane not in observed:
                planned = geometry['first_distance_m'] + (plane-1)*geometry['step_m']
                if isfinite(planned):
                    layers.add((plane,round(planned,9)))
        layer_ids = {(plane,distance):str(i) for i,(plane,distance) in
                     enumerate(sorted(layers,key=lambda layer:(layer[1],layer[0])))}
        group['layers'] = [dict(id=key,plane=plane,distance_m=distance,planned=plane not in observed)
                           for (plane,distance),key in layer_ids.items()]
        trials = group.pop('trials')
        cells = {}
        for (cfg_id,plane,distance,node), measurements in trials.items():
            layer = layer_ids[(plane,distance)]
            cells.setdefault(cfg_id,{})[f'{layer}:{node}'] = summarize_position(measurements,group['settings'])
        group['cells']=cells
        group['id']=str(index)
        result.append(group)
    return result

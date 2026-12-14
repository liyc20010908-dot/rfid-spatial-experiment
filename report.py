"""Offline interactive HTML: no CDN, no Python plot dependencies, PNG via canvas."""
import json
import re
from collections import Counter
from pathlib import Path
from analysis import aggregate,condition_summaries,minimum_configurations,tested_limits,temp_valid
from storage import write_csv
from i18n import CATALOG,ENUM_ZH,LANGUAGES
from spatial import build_spatial_profiles,merged_report_configs


def generate(session,project,language='zh'):
    if language not in LANGUAGES:language='zh'
    runs=session.runs();points=aggregate(runs)
    summaries=condition_summaries(runs);minimum=minimum_configurations(summaries);limits=tested_limits(summaries)
    write_csv(session.path/'condition_summary.csv',summaries)
    write_csv(session.path/'minimum_configurations.csv',minimum)
    write_csv(session.path/'tested_limits.csv',limits)
    plane_temperature={}
    poll_facts={}
    queries={}
    for run in runs:
        if run['status']=='COMPLETE' and run['conditions']['mode']=='plane' and run['result']:
            polls=session.polls(run['id'])
            counts=Counter(poll['antenna'] for poll in polls)
            poll_facts[run['id']]=dict(queries=counts,epcs={epc for poll in polls for epc in poll['epcs']})
            config_id=run['conditions']['config']['id']
            angle=str(run['conditions']['angle_deg'])
            queries.setdefault(config_id,{}).setdefault(angle,Counter()).update(counts)
        if run['status']=='COMPLETE' and 'temperature_pass_count' in (run['result'] or {}):
            settings=run['conditions']['settings']
            traces={}
            for row in session.readings(run['id']):
                if 0<=row['t']<=run['end_s'] and temp_valid(row,settings):
                    traces.setdefault(row['epc'],[]).append([row['t'],row['temperature']])
            plane_temperature[str(run['id'])]=traces
    data=dict(language=language,project=project,demo=session.metadata['demo'],points=points,runs=runs,summaries=summaries,minimum=minimum,limits=limits,
              traces={str(r['id']):session.readings(r['id']) for r in runs if r['conditions']['mode'] in ('cooling','dynamic')},
              vehicle_speeds={str(r['id']):session.vehicle_speeds(r['id']) for r in runs if r['conditions'].get('vehicle')},
              events={str(r['id']):session.events(r['id']) for r in runs},plane_temperature=plane_temperature,
              configs=merged_report_configs(project,runs),antenna_queries=queries,
              spatial_profiles=build_spatial_profiles(runs,poll_facts,project['geometry']))
    write_csv(session.path/'point_summary.csv',points)
    def safe_json(value):return json.dumps(value,ensure_ascii=False,allow_nan=False).replace('<',chr(92)+'u003c').replace('&',chr(92)+'u0026')
    payload=safe_json(data)
    template=Path(__file__).with_name('report_template.html').read_text(encoding='utf-8')

    bootstrap=Path(__file__).with_name('report_i18n.js').read_text(encoding='utf-8').replace('__TRANSLATIONS__',safe_json(CATALOG)).replace('__ENUM_ZH__',safe_json(ENUM_ZH))
    spatial=Path(__file__).with_name('report_spatial.js').read_text(encoding='utf-8')
    style=Path(__file__).with_name('report_spatial.css').read_text(encoding='utf-8')
    template=template.replace('<html lang="zh-CN">',f'<html lang="{language}" data-ui-language="{language}">')
    parts={'__DATA__':payload,'__I18N_BOOTSTRAP__':bootstrap,'__SPATIAL_SCRIPT__':spatial,'__SPATIAL_STYLE__':style}
    # Substitute once so a literal marker in user data stays literal.
    report=re.sub('|'.join(parts),lambda match:parts[match.group()],template)
    path=session.path/'report.html'
    pending=path.with_suffix('.html.tmp')
    pending.write_text(report,encoding='utf-8')
    pending.replace(path)
    return path

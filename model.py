"""Validated geometry, bindings and immutable acquisition conditions. SI internally."""
from __future__ import annotations
import copy, math, re
from dataclasses import dataclass, asdict


def number(v, low=None, high=None):
    x=float(v)
    if not math.isfinite(x) or (low is not None and x<low) or (high is not None and x>high):
        raise ValueError(f'数值 {v} 超出允许范围 {low}–{high}')
    return x


def integer(v, low=1, high=10000):
    x=number(v,low,high)
    if int(x)!=x: raise ValueError('数量必须为整数')
    return int(x)


def epc_id(v):
    s=re.sub(r'[\s:-]','',str(v)).upper()
    if not re.fullmatch(r'[0-9A-F]{8,128}',s) or len(s)%2: raise ValueError('EPC应为完整的偶数位十六进制字符，至少8位')
    return s


def column_name(i):
    s=''
    while i>=0: s=chr(65+i%26)+s; i=i//26-1
    return s


@dataclass
class Geometry:
    columns:int=3
    rows:int=5
    horizontal_m:float=.30
    vertical_m:float=.20
    center_height_m:float=1.0
    lateral_m:float=0.0
    first_distance_m:float=1.5
    planes:int=5
    step_m:float=.25

    def validate(self):
        self.columns=integer(self.columns,1,26);self.rows=integer(self.rows,1,100)
        if self.columns*self.rows>500: raise ValueError('单面最多500个测点')
        self.planes=integer(self.planes,1,100)
        self.horizontal_m=number(self.horizontal_m,.001,100)
        self.vertical_m=number(self.vertical_m,.001,100)
        self.center_height_m=number(self.center_height_m,0,100)
        self.lateral_m=number(self.lateral_m,-100,100)
        self.first_distance_m=number(self.first_distance_m,.001,1000)
        self.step_m=number(self.step_m,0,100)
        if self.planes>1 and self.step_m<=0: raise ValueError('多个测试面时移动间距须大于0')
        if self.center_height_m-(self.rows-1)*self.vertical_m/2<0: raise ValueError('点阵最低一行低于地面，请提高中心高度或缩小间距')
        return self

    def nodes(self):
        self.validate()
        return [dict(node=f'{column_name(c)}{r+1}',column=c,row=r,
                     x_m=round(self.lateral_m+(c-(self.columns-1)/2)*self.horizontal_m,9),
                     z_m=round(self.center_height_m+((self.rows-1)/2-r)*self.vertical_m,9))
                for r in range(self.rows) for c in range(self.columns)]

    def distances(self):return [round(self.first_distance_m+i*self.step_m,9) for i in range(self.planes)]
    def to_dict(self):return asdict(self.validate())


DEFAULT_SETTINGS=dict(sample_s=10.0,repeats=3,reads_per_visit=1,min_reads=3,
    rssi_threshold=10,static_max_std=3.0,gap_s=.5,temp_rssi_low=8,temp_rssi_high=15,
    temperature_low=-40.,temperature_high=85.,required_tag_rate=1.,required_pass_rate=1.,
    speed_tolerance_pct=15.,track_m=2.,target_speed_mps=.2,
    angles=[0.,-15.,15.,-30.,30.],rotation_axis='绕竖直轴左右转',
    baseline_s=10.,spray_s=10.,observe_s=60.,target_drop_c=.5,confirm_count=2,
    reference_tolerance_s=.5,temperature_gap_s=2.,temperature_p95_s=1.,temperature_min_reads=10)

BINDING_LAYOUT_FIELDS=('columns','rows','horizontal_m','vertical_m','center_height_m','lateral_m')


def validate_settings(s):
    v=dict(DEFAULT_SETTINGS,**s)
    for key in ['sample_s','gap_s','baseline_s','spray_s','observe_s','target_drop_c','track_m','target_speed_mps','reference_tolerance_s','temperature_gap_s','temperature_p95_s']:
        v[key]=number(v[key],.001,100000)
    for key in ['repeats','reads_per_visit','min_reads','confirm_count']:v[key]=integer(v[key],1,10000)
    v['temperature_min_reads']=integer(v['temperature_min_reads'],2,10000)
    if v['reads_per_visit']>5:raise ValueError('每次天线读取次数须为1–5')
    for key in ['rssi_threshold','temp_rssi_low','temp_rssi_high']:v[key]=integer(v[key],0,31)
    if v['temp_rssi_low']>v['temp_rssi_high']: raise ValueError('测温RSSI下限不能大于上限')
    for key in ['static_max_std','speed_tolerance_pct']:v[key]=number(v[key],0,1000)
    for key in ['required_tag_rate','required_pass_rate']:v[key]=number(v[key],.01,1)
    v['temperature_low']=number(v['temperature_low'],-273,1000)
    v['temperature_high']=number(v['temperature_high'],-273,1000)
    if v['temperature_low']>=v['temperature_high']:raise ValueError('温度质量范围上限须大于下限')
    v['angles']=list(dict.fromkeys(number(a,-180,180) for a in v['angles']))
    if not v['angles']:raise ValueError('至少填写一个标签角度')
    return v


def configuration(config_id,name,antennas):
    ports=[]
    for a in antennas:
        port=integer(a['port'],1,3)
        if port in ports: raise ValueError('天线端口不能重复')
        ports.append(port)
        for k in ['x_m','y_m','z_m','yaw_deg','pitch_deg']:
            a[k]=number(a[k],-180 if k.endswith('deg') else -100,180 if k.endswith('deg') else 100)
        if a['z_m']<0:raise ValueError('天线离地高度不能为负')
    if not ports:raise ValueError('至少启用一根天线')
    return dict(id=str(config_id),name=name.strip() or str(config_id),antennas=copy.deepcopy(antennas))


class Project:
    def __init__(self,data=None):
        self.data=data or dict(schema_version=1,name='平面覆盖实验01',unit='cm',geometry=Geometry().to_dict(),
            settings=copy.deepcopy(DEFAULT_SETTINGS),bindings={},configurations=[],note='固定参考面Y=0；Z为离地高度；从天线侧看由左到右、由上到下编号')
        self.validate()
    @property
    def geometry(self):return Geometry(**self.data['geometry']).validate()
    @property
    def settings(self):return validate_settings(self.data['settings'])
    @property
    def active_configurations(self):
        return [cfg for cfg in self.data['configurations'] if not cfg.get('archived',False)]

    @property
    def empty_nodes(self):
        return frozenset(self.data['empty_nodes'])

    @property
    def node_labels(self):
        return self.data.get('node_labels',{})

    def layout_nodes(self):
        labels=self.node_labels
        return [dict(point,slot=point['node'],node=labels.get(point['node'],point['node']))
                for point in self.geometry.nodes()]

    def active_nodes(self):
        empty=self.empty_nodes
        return [point for point in self.layout_nodes() if point['slot'] not in empty]

    def set_node_empty(self,slot,empty):
        slots=[point['node'] for point in self.geometry.nodes()]
        if slot not in slots:
            raise ValueError('不存在此测点')
        vacancies=set(self.empty_nodes)
        if empty==(slot in vacancies):
            return
        label=self.node_labels.get(slot,slot)
        if empty:
            if label in self.data['bindings']:
                raise ValueError('请先解绑当前测点，再标记为空位')
            vacancies.add(slot)
            if len(vacancies)==len(slots):
                raise ValueError('点阵至少需要保留一个标签测点')
        else:
            if any(point['node']==label for point in self.active_nodes()):
                raise ValueError('恢复此空位会造成标签编号重复')
            vacancies.remove(slot)
        self.data['empty_nodes']=[name for name in slots if name in vacancies]

    def get_configuration(self,config_id):
        return next((cfg for cfg in self.data['configurations'] if cfg['id']==config_id),None)

    def reserve_configuration_ids(self,ids):
        numbers = [int(cfg_id[1:]) for cfg_id in ids if re.fullmatch(r'C[0-9]+',cfg_id)]
        self.data['next_configuration_number'] = max(
            self.data.get('next_configuration_number',1),max(numbers,default=0)+1)

    def note_configuration_use(self,ids):
        used=set(ids)
        if not used:
            return
        self.reserve_configuration_ids(used)
        for config_id in used:
            config=self.get_configuration(config_id)
            if config is not None:
                config['used']=True

    def save_configuration(self,name,antennas,names,config_id=None):
        old=self.get_configuration(config_id)
        if config_id is not None:
            if old is None or old.get('archived') or old.get('used'):
                raise ValueError('只能直接修改尚未使用的配置，其他配置请另存')
            new_id=config_id
        else:
            self.reserve_configuration_ids(cfg['id'] for cfg in self.data['configurations'])
            new_id=f'C{self.data["next_configuration_number"]:02d}'
        cfg=configuration(new_id,name,antennas)
        cfg['display_names']=self.configuration_names(names)
        configurations=self.data['configurations']
        if old is None:
            configurations.append(cfg)
            self.reserve_configuration_ids([new_id])
        else:
            configurations[configurations.index(old)]=cfg
        return cfg

    @staticmethod
    def configuration_names(names):
        return {lang:value.strip() for lang,value in names.items()
                if lang in ('en','ja') and isinstance(value,str) and value.strip()}

    def save_configuration_names(self,config_id,names):
        cfg=self.get_configuration(config_id)
        if cfg is None:
            raise ValueError('请先选中一套天线配置')
        cfg['display_names']=self.configuration_names(names)

    def remove_or_restore_configuration(self,config_id):
        cfg=self.get_configuration(config_id)
        if cfg is None:
            raise ValueError('请先选中一套天线配置')
        self.reserve_configuration_ids(c['id'] for c in self.data['configurations'])
        if cfg.get('archived'):
            cfg['archived']=False
            return 'restored'
        if cfg.get('used'):
            cfg['archived']=True
            return 'archived'
        self.data['configurations'].remove(cfg)
        return 'deleted'
    def validate(self):
        # Confirmed experiment rule: continue for tags with a valid baseline.
        self.data['baseline_policy']='allow'
        self.data['geometry']=Geometry(**self.data['geometry']).to_dict()
        self.data['settings']=validate_settings(self.data.get('settings',{}))
        seen=set();slots={p['node'] for p in self.geometry.nodes()}
        vacancies=self.data.setdefault('empty_nodes',[])
        if not isinstance(vacancies,list) or any(not isinstance(node,str) for node in vacancies):
            raise ValueError('空位须用测点编号列表表示')
        empty=set(vacancies)
        if len(empty)!=len(vacancies) or not empty<=slots:
            raise ValueError('空位测点编号重复或超出点阵范围')
        if empty==slots:
            raise ValueError('点阵至少需要保留一个标签测点')
        labels=self.node_labels
        if not isinstance(labels,dict) or not labels.keys()<=slots or any(
            not isinstance(label,str) or not re.fullmatch(r'[A-Z]+[1-9][0-9]*',label)
            for label in labels.values()
        ):
            raise ValueError('标签编号须使用有效的测点位置和编号，例如 E1')
        active_slots=slots-empty
        active={labels.get(slot,slot) for slot in active_slots}
        if len(active)!=len(active_slots):
            raise ValueError('标签编号不能重复')
        inactive={labels.get(slot,slot) for slot in empty}
        for node,e in self.data.get('bindings',{}).items():
            if node not in active:
                if node in inactive:raise ValueError('空位不能绑定标签')
                raise ValueError('绑定表与点阵尺寸不符')
            e=epc_id(e)
            if e in seen:raise ValueError('同一EPC不能绑定到两个测点')
            seen.add(e);self.data['bindings'][node]=e
        ids=set()
        for cfg in self.data.get('configurations',[]):
            configuration(cfg['id'],cfg['name'],cfg['antennas'])
            if cfg['id'] in ids:raise ValueError('配置编号不能重复')
            ids.add(cfg['id'])
        return self
    def bind(self,node,epc):
        epc=epc_id(epc)
        if not any(point['node']==node for point in self.active_nodes()):
            if any(point['node']==node for point in self.layout_nodes()):
                raise ValueError('空位不能绑定标签')
            raise ValueError('不存在此测点')
        if any(e==epc and n!=node for n,e in self.data['bindings'].items()):raise ValueError('该EPC已绑定到其他测点')
        self.data['bindings'][node]=epc
    def replace_geometry(self,geometry,clear_bindings=False):
        """Apply geometry while keeping EPC bindings when node names are unchanged."""
        geometry=geometry if isinstance(geometry,Geometry) else Geometry(**geometry)
        geometry.validate();old=self.geometry
        shape_changed=(old.columns,old.rows)!=(geometry.columns,geometry.rows)
        if shape_changed and not clear_bindings:
            if self.node_labels:
                raise ValueError('列数或行数改变后须重新设置标签编号')
            if self.empty_nodes:
                raise ValueError('列数或行数改变后须重新设置空位')
            if self.data['bindings']:
                raise ValueError('列数或行数改变后须重新绑定标签')
        self.data['geometry']=geometry.to_dict()
        if shape_changed and clear_bindings:
            self.data['bindings']={}
            self.data['empty_nodes']=[]
            self.data.pop('node_labels',None)
        self.validate();return shape_changed

    def binding_document(self):
        bindings=self.data['bindings']
        ordered={point['node']:bindings[point['node']] for point in self.active_nodes()
                 if point['node'] in bindings}
        document=dict(geometry=self.geometry.to_dict(),bindings=ordered)
        if self.empty_nodes:
            key='empty_slots' if self.node_labels else 'empty_nodes'
            document[key]=self.data['empty_nodes'].copy()
        if self.node_labels:
            document['node_labels']={point['slot']:point['node'] for point in self.layout_nodes()
                                     if point['slot'] in self.node_labels}
        return document
    def with_bindings(self,document):
        """Validate a binding file without changing the current experiment."""
        if not isinstance(document,dict) or not isinstance(document.get('geometry'),dict) or not isinstance(document.get('bindings'),dict):
            raise ValueError('绑定文件须包含geometry点阵参数和bindings标签表，请选择保存的绑定JSON文件')
        if any(not isinstance(node,str) or not isinstance(epc,str) for node,epc in document['bindings'].items()):
            raise ValueError('绑定表的测点编号和EPC必须为文本')
        trial=copy.deepcopy(self.data)
        try:saved=Geometry(**document['geometry']).to_dict()
        except TypeError as exc:raise ValueError('绑定文件的点阵参数格式不正确') from exc
        # A binding belongs to physical tag positions. The distance sweep is a
        # separate experiment plan and may legitimately change between runs.
        geometry=self.geometry.to_dict()
        for key in BINDING_LAYOUT_FIELDS:geometry[key]=saved[key]
        trial['geometry']=geometry
        trial['bindings']=copy.deepcopy(document['bindings'])
        trial['empty_nodes']=copy.deepcopy(document.get('empty_slots',document.get('empty_nodes',[])))
        if 'node_labels' in document:
            trial['node_labels']=copy.deepcopy(document['node_labels'])
        else:
            trial.pop('node_labels',None)
        return Project(trial)
    def snapshot(self,config_id,plane,actual_distance,angle,mode,**extra):
        self.validate()
        active=self.active_nodes()
        if len(self.data['bindings'])!=len(active):raise ValueError('请先完成全部标签绑定')
        cfg=self.get_configuration(config_id)
        if cfg is None or cfg.get('archived'):raise ValueError('请先建立并选择天线配置')
        plane=integer(plane,1,self.geometry.planes)
        d=number(actual_distance,.001,1000)
        nodes=[dict(n,epc=self.data['bindings'][n['node']],y_m=d) for n in active]
        return dict(schema_version=1,project=self.data['name'],mode=mode,plane=plane,
                    planned_distance_m=self.geometry.distances()[plane-1],actual_distance_m=d,
                    angle_deg=number(angle,-180,180),rotation_axis=self.settings['rotation_axis'],
                    config=copy.deepcopy(cfg),settings=copy.deepcopy(self.settings),nodes=nodes,
                    geometry=self.geometry.to_dict(),note=self.data['note'],
                    baseline_policy=self.data['baseline_policy'],**extra)

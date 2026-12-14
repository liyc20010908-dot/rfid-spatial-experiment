"""RFID spatial experiment workbench. Desktop acquisition, offline HTML reports."""
from __future__ import annotations
import argparse,copy,csv,json,math,os,platform,queue,re,sqlite3,statistics,subprocess,sys,time,traceback
from pathlib import Path
from datetime import datetime
from uuid import uuid4
import tkinter as tk
from tkinter import ttk,filedialog,messagebox
from model import Geometry,Project,DEFAULT_SETTINGS,number,integer,epc_id
from storage import Session,atomic_json,json_filename
from reader import ReaderWorker,DemoWorker,detect_reader_port
from analysis import summarize,temp_valid,aggregate,condition_summaries
from report import generate
from dataclasses import asdict
from vehicle import DEMO_CRITERIA, SimulatedVehicle, VehicleWorker
from i18n import LANGUAGES,LocalizedStringVar,LocalizedChoice,translate

ROOT=Path(__file__).resolve().parent
LABELS=['设备与实验设置','测试平面与标签绑定','平面信号与角度测试','喷洒降温试验','天线配置与对比','动态速度验证','结果与实验报告']


def guarded(fn):
    def call(self,*args,**kwargs):
        try:return fn(self,*args,**kwargs)
        except Exception as e:
            self.log(str(e));messagebox.showerror(self.tr('请检查设置'),self.tr(str(e)),parent=self.root)
    return call


def open_path(path):
    if sys.platform=='darwin':subprocess.Popen(['open',str(path)])
    elif os.name=='nt':os.startfile(path)
    else:subprocess.Popen(['xdg-open',str(path)])


class App:
    def tr(self,text):return translate(str(text),self.language)
    @property
    def selected_node(self):
        if self.selected_slot in self.project.empty_nodes:
            return None
        return self.project.node_labels.get(self.selected_slot,self.selected_slot)

    def register_texts(self):
        def visit(widget):
            options=widget.keys()
            if 'text' in options and widget is not self.mode_label and not ('textvariable' in options and widget.cget('textvariable')):
                text=str(widget.cget('text'))
                if text and text!='Language / 语言 / 言語':self.static_texts.append((widget,text))
            if isinstance(widget,ttk.Treeview):
                for column in widget['columns']:self.heading_texts.append((widget,column,widget.heading(column,'text')))
            for child in widget.winfo_children():visit(child)
        visit(self.root)
    def apply_language(self):
        self.root.title(self.tr('RFID 空间点阵实验'))
        for widget,text in self.static_texts:widget.configure(text=self.tr(text))
        for widget,column,text in self.heading_texts:widget.heading(column,text=self.tr(text))
        for index,button in enumerate(self.nav_buttons):button.configure(text=f'{index+1}  {self.tr(LABELS[index])}',width=28 if self.language=='en' else 23)
        for variable in self.localized_vars:variable.refresh()
        for choice in self.localized_choices:choice.refresh()
        self.mode_label.configure(text=self.tr('DEMO 示例数据' if self.demo else '真实设备模式'))
        family='Hiragino Sans' if self.language=='ja' else 'Helvetica' if self.language=='en' else 'Heiti SC'
        style=ttk.Style(self.root);style.configure('.',font=(family,11));style.configure('Title.TLabel',font=(family,19 if self.language=='en' else 21,'bold'));style.configure('TLabelframe.Label',font=(family,12,'bold'))
        self.log_widget.configure(state='normal');self.log_widget.delete('1.0','end')
        for timestamp,text in self.log_entries:self.log_widget.insert('end',timestamp+' '+self.tr(text)+'\n')
        self.log_widget.configure(state='disabled');self.log_widget.see('end')
        self.refresh_configs();self.refresh_results();self.draw_grid('binding');self.draw_plane_results();self.draw_temperature()
    @guarded
    def change_language(self,event=None):
        self.language=next(code for code,label in LANGUAGES.items() if label==self.language_var.get())
        atomic_json(ROOT/'ui_preferences.json',{'language':self.language})
        self.apply_language();self.log('界面语言已切换为 '+LANGUAGES[self.language])

    def __init__(self,root,demo=False,data_root=None,language=None):
        self.root=root;self.localized_vars=[];self.localized_choices=[];self.static_texts=[];self.heading_texts=[];self.log_entries=[]
        try:preferred=json.loads((ROOT/'ui_preferences.json').read_text(encoding='utf-8')).get('language','zh')
        except (OSError,ValueError,TypeError,AttributeError):preferred='zh'
        self.language=language if language in LANGUAGES else preferred if preferred in LANGUAGES else 'zh'
        self.demo=demo;self.data_root=Path(data_root or ROOT/'experiment_logs')
        self.project=Project();self.session=None;self.worker=None;self.ready=False;self.events=queue.Queue();self.active=None
        self.vehicle_worker=None
        self.vehicle_feedback=None
        self.vehicle_accepted=None
        self.vehicle_pending=None
        self.vehicle_motion_pending=False
        self.vehicle_request_id=None
        self.presence={};self.binding_scan_t=None;self.selected_slot='A1';self.reference=[];self.unit='cm';self.last_error=None
        self.latest={};self.report_path=None;self.tick_id=None
        self.plane_view=tk.StringVar(master=root,value='rssi')
        self.plane_history=None
        self.root.title('RFID 空间点阵实验');self.root.geometry(f'{min(1440,root.winfo_screenwidth()-50)}x{min(940,root.winfo_screenheight()-90)}');self.root.minsize(1080,720)
        style=ttk.Style();style.theme_use('clam');style.configure('.',font=('Heiti SC',11));style.configure('TFrame',background='#f3f6fb');style.configure('TLabel',background='#f3f6fb',foreground='#20334f');style.configure('TButton',padding=(10,7));style.configure('Primary.TButton',foreground='white',background='#1764ed');style.configure('Title.TLabel',font=('Heiti SC',21,'bold'));style.configure('TLabelframe',background='#f3f6fb');style.configure('TLabelframe.Label',font=('Heiti SC',12,'bold'))
        self.vars={};self.geo_vars={};self.config_vars={};self.cfg_var=tk.StringVar();self.plane_var=tk.StringVar(value='1');self.angle_var=tk.StringVar(value='0');self.actual_var=tk.StringVar(value='150')
        self.mode_var=tk.StringVar(value='演示模式' if demo else '真实设备');self.port_var=tk.StringVar(value=detect_reader_port());self.project_name=tk.StringVar(value=self.project.data['name']);self.unit_var=tk.StringVar(value='cm')
        self.install_ok=tk.BooleanVar(value=False);self.distance_ok=tk.BooleanVar(value=False);self.env_var=tk.StringVar();self.epc_var=tk.StringVar();self.binding_status=LocalizedStringVar(self,value='尚未识别标签');self.status=LocalizedStringVar(self,value='未连接读写器');self.run_status=LocalizedStringVar(self,value='准备就绪后开始采样');self.folder_var=LocalizedStringVar(self,value='尚未建立实验目录');self.cool_status=LocalizedStringVar(self,value='先采集基准，再手动记录喷洒开始/结束');self.config_name=tk.StringVar(value='单天线正对');self.notes=tk.StringVar(value=self.project.data['note'])
        self.build_shell();self.build_setup();self.build_geometry();self.build_plane();self.build_cooling();self.build_configs();self.build_dynamic();self.build_report()
        self.populate();self.register_texts();self.apply_language();self.show_page(0);root.protocol('WM_DELETE_WINDOW',self.close);root.bind('<space>',self.space);root.bind_all('<MouseWheel>',self.scroll_page,add='+')
        self.refresh_vehicle()
        self.actual_var.trace_add('write',lambda *_:self.draw_plane_results())
        self.tick_id=root.after(50,self.tick)

    def build_shell(self):
        header=ttk.Frame(self.root,padding=12);header.pack(fill='x');ttk.Label(header,text='RFID 空间点阵实验',style='Title.TLabel').pack(side='left');ttk.Label(header,textvariable=self.status).pack(side='right');self.mode_label=ttk.Label(header,text='DEMO 示例数据' if self.demo else '真实设备模式',foreground='#ac5600');self.mode_label.pack(side='right',padx=18)
        language_row=ttk.Frame(self.root,padding=(12,0,12,5));language_row.pack(fill='x');ttk.Label(language_row,text='Language / 语言 / 言語').pack(side='left');self.language_var=tk.StringVar(value=LANGUAGES[self.language]);self.language_picker=ttk.Combobox(language_row,textvariable=self.language_var,values=list(LANGUAGES.values()),state='readonly',width=14);self.language_picker.pack(side='left',padx=8);self.language_picker.bind('<<ComboboxSelected>>',self.change_language)
        shell=ttk.Frame(self.root);shell.pack(fill='both',expand=True);nav=ttk.Frame(shell,padding=10);nav.pack(side='left',fill='y');self.nav_buttons=[]
        content=ttk.Frame(shell);content.pack(side='left',fill='both',expand=True);self.pages=[];self.page_canvases=[]
        for i,title in enumerate(LABELS):
            b=ttk.Button(nav,text=f'{i+1}  {title}',command=lambda i=i:self.show_page(i),width=23);b.pack(fill='x',pady=5);self.nav_buttons.append(b)
            outer=ttk.Frame(content);can=tk.Canvas(outer,bg='#f3f6fb',highlightthickness=0)
            scroll=ttk.Scrollbar(outer,orient='vertical',command=can.yview);scroll.pack(side='right',fill='y')
            horizontal=ttk.Scrollbar(outer,orient='horizontal',command=can.xview);horizontal.pack(side='bottom',fill='x')
            can.configure(yscrollcommand=scroll.set,xscrollcommand=horizontal.set);can.pack(side='left',fill='both',expand=True)
            body=ttk.Frame(can,padding=14);win=can.create_window((0,0),window=body,anchor='nw')
            def fit(event=None,c=can,b=body,w=win):
                c.itemconfigure(w,width=max(c.winfo_width(),b.winfo_reqwidth()));c.configure(scrollregion=c.bbox('all'))
            body.bind('<Configure>',fit);can.bind('<Configure>',fit)
            ttk.Label(body,text=title,style='Title.TLabel').pack(anchor='w',pady=(0,12));self.pages.append((outer,body));self.page_canvases.append(can)
        footer=ttk.Frame(self.root);footer.pack(fill='x');self.log_widget=tk.Text(footer,height=3,font=('Heiti SC',10),state='disabled',bg='#eaf0f8');self.log_widget.pack(fill='x')
    def show_page(self,i):
        for j,(p,_) in enumerate(self.pages):
            p.pack_forget();self.nav_buttons[j].configure(style='Primary.TButton' if j==i else 'TButton')
        self.pages[i][0].pack(fill='both',expand=True);self.page_index=i
        if i==2:self.draw_plane_results()
        if i==6:self.refresh_results()
    def scroll_page(self,event):
        if event.widget.winfo_class() in ('Treeview','Text','TCombobox'):return
        if event.delta:
            steps=-int(event.delta/120) if abs(event.delta)>=120 else (-1 if event.delta>0 else 1)
            self.page_canvases[self.page_index].yview_scroll(steps,'units')
    def box(self,parent,title):
        b=ttk.LabelFrame(parent,text=title,padding=12);b.pack(fill='x',pady=7);return b
    def field(self,parent,label,var,row,col=0,width=12,values=None):
        ttk.Label(parent,text=label).grid(row=row,column=col,sticky='w',padx=(0,8),pady=5)
        if values is None:w=ttk.Entry(parent,textvariable=var,width=width)
        else:w=ttk.Combobox(parent,textvariable=var,values=values,width=width,state='readonly')
        if values and any(re.search('[\u4e00-\u9fff]',str(v)) for v in values):self.localized_choices.append(LocalizedChoice(self,w,var,values))
        w.grid(row=row,column=col+1,sticky='w',padx=(0,18),pady=5);return w
    def tree(self,parent,cols,height=9):
        f=ttk.Frame(parent);f.pack(fill='both',expand=True);t=ttk.Treeview(f,columns=[k for k,_ in cols],show='headings',height=height)
        for k,label in cols:t.heading(k,text=label);t.column(k,width=105,anchor='center',stretch=True)
        v=ttk.Scrollbar(f,orient='vertical',command=t.yview);h=ttk.Scrollbar(f,orient='horizontal',command=t.xview);t.configure(yscrollcommand=v.set,xscrollcommand=h.set);t.grid(row=0,column=0,sticky='nsew');v.grid(row=0,column=1,sticky='ns');h.grid(row=1,column=0,sticky='ew');f.columnconfigure(0,weight=1);f.rowconfigure(0,weight=1);return t
    def config_picker(self,parent):
        f=ttk.Frame(parent);f.pack(fill='x',pady=5);ttk.Label(f,text='天线配置').pack(side='left');w=ttk.Combobox(f,textvariable=self.cfg_var,state='readonly',width=14);w.pack(side='left',padx=8);w.bind('<<ComboboxSelected>>',self.config_selected);self.config_pickers.append(w);ttk.Button(f,text='新建 / 查看配置',command=lambda:self.show_page(4)).pack(side='left');ttk.Checkbutton(f,text='已核对实际天线安装',variable=self.install_ok).pack(side='left',padx=10)

    def build_setup(self):
        p=self.pages[0][1];b=self.box(p,'实验项目与设备')
        self.field(b,'实验名称',self.project_name,0,width=27);self.field(b,'连接模式',self.mode_var,0,2,values=['真实设备','演示模式']);self.mode_var.trace_add('write',lambda *_:self.change_mode())
        self.port_combo=self.field(b,'读写器串口',self.port_var,1,width=32,values=[]);ttk.Button(b,text='刷新串口',command=self.refresh_ports).grid(row=1,column=2);ttk.Button(b,text='连接读写器',style='Primary.TButton',command=self.connect).grid(row=2,column=0,pady=7);ttk.Button(b,text='断开连接',command=self.disconnect).grid(row=2,column=1,sticky='w')
        row=ttk.Frame(p);row.pack(fill='x')
        for name,fn in [('新实验（沿用设置）',self.new_session),('恢复实验与进度',self.restore),('加载项目设置',self.load_project),('保存项目设置',self.save_project_dialog)]:ttk.Button(row,text=name,command=fn).pack(side='left',padx=3,pady=6)
        b=self.box(p,'公共采样与评价条件（首次记录后固定）')
        fields=[('sample_s','每次定时采样 (s)'),('repeats','每条件重复次数'),('reads_per_visit','每次天线访问读取数'),('min_reads','每标签最少有效/达标读取'),('rssi_threshold','覆盖RSSI下限 (原始码)'),('static_max_std','静态RSSI标准差上限'),('gap_s','读取中断阈值 (s)'),('required_tag_rate','要求合格标签率 (%)'),('required_pass_rate','条件要求通过率 (%)'),('speed_tolerance_pct','速度允许误差 (±%)'),('temp_rssi_low','测温RSSI下限'),('temp_rssi_high','测温RSSI上限')]
        for i,(key,title) in enumerate(fields):
            v=tk.StringVar();self.vars[key]=v;self.field(b,title,v,i//2,(i%2)*2)
        self.vars['angles']=tk.StringVar();self.vars['rotation_axis']=tk.StringVar()
        self.field(b,'标签角度列表 (°，逗号分隔)',self.vars['angles'],6,width=30)
        self.field(b,'标签旋转方式',self.vars['rotation_axis'],7,width=30,values=['绕竖直轴左右转','上下倾斜','标签平面内旋转'])
        ttk.Label(b,text='阈值为预实验起点，须按工作要求确认。未读到不填RSSI=0；测温质量与覆盖判定分别记录。',wraplength=920).grid(row=8,column=0,columnspan=4,sticky='w',pady=10)
        b=self.box(p,'平面测温稳定性判定')
        for i,(key,title) in enumerate([
            ('temperature_p95_s','温度更新间隔P95上限 (s)'),
            ('temperature_gap_s','温度未更新超时 (s)'),
            ('temperature_min_reads','每标签最少有效温度条数'),
        ]):
            self.vars[key]=tk.StringVar(master=self.root)
            self.field(b,title,self.vars[key],i//2,(i%2)*2)
        b=self.box(p,'安装与环境说明');ttk.Entry(b,textvariable=self.notes,width=110).pack(fill='x');ttk.Button(p,text='保存公共设置',command=self.apply_settings).pack(anchor='e',pady=8)

    def build_geometry(self):
        p=self.pages[1][1];b=self.box(p,'测试平面参数');self.field(b,'长度单位',self.unit_var,0,values=['cm','m']).bind('<<ComboboxSelected>>',self.change_unit)
        titles=[('columns','列数'),('rows','行数'),('horizontal_m','横向中心间距'),('vertical_m','纵向中心间距'),('center_height_m','点阵中心离地高度'),('lateral_m','相对参考中心横向偏移'),('first_distance_m','首个平面垂直距离'),('planes','测试面数量（包含首面）'),('step_m','每次移动距离')]
        for i,(key,title) in enumerate(titles):
            v=tk.StringVar();self.geo_vars[key]=v;self.field(b,title,v,1+i//2,(i%2)*2)
        self.geometry_hint=LocalizedStringVar(self,);ttk.Label(b,textvariable=self.geometry_hint,wraplength=1000).grid(row=6,column=0,columnspan=4,sticky='w',pady=8);ttk.Button(b,text='应用点阵与距离',style='Primary.TButton',command=self.apply_geometry).grid(row=7,column=3,sticky='e')
        b=self.box(p,'逐枚标签绑定（从天线侧看，左到右、上到下）');side=ttk.Frame(b);side.pack(side='right',fill='y',padx=12);self.bind_canvas=tk.Canvas(b,height=390,bg='white',highlightthickness=0);self.bind_canvas.pack(side='left',fill='both',expand=True);self.bind_canvas.bind('<Configure>',lambda e:self.draw_grid('binding'));self.bind_canvas.bind('<Button-1>',self.bind_click)
        self.bind_count=LocalizedStringVar(self,);ttk.Label(side,textvariable=self.bind_count,font=('Heiti SC',14,'bold')).pack(anchor='w',pady=8);ttk.Label(side,textvariable=self.binding_status,wraplength=300).pack(anchor='w',pady=8);ttk.Label(side,text='候选/手动填写完整EPC').pack(anchor='w');ttk.Entry(side,textvariable=self.epc_var,width=32).pack(pady=8)
        ttk.Button(side,text='识别当前一枚',command=self.scan_binding).pack(fill='x',pady=4);ttk.Button(side,text='确认绑定并下一枚',style='Primary.TButton',command=self.confirm_binding).pack(fill='x',pady=4);ttk.Button(side,text='解绑当前测点',command=self.unbind).pack(fill='x',pady=4)
        ttk.Button(side,text='标记或取消空位',command=self.toggle_empty_node).pack(fill='x',pady=4)
        ttk.Button(side,text='整面扫描核对',command=self.check_bindings).pack(fill='x',pady=4);ttk.Button(side,text='加载绑定表',command=self.load_bindings).pack(fill='x',pady=4);ttk.Button(side,text='保存绑定表',command=self.save_bindings).pack(fill='x',pady=4);ttk.Button(side,text='演示：填充当前点阵模拟标签',command=self.demo_bindings).pack(fill='x',pady=10)
        ttk.Label(p,text='先识别一枚，再贴到对应标记处。多个未绑定EPC时不自动按信号最强绑定。移动整块支架后沿用原绑定。',wraplength=1000).pack(anchor='w',pady=8)

    def build_plane(self):
        self.config_pickers=[];p=self.pages[2][1];b=self.box(p,'本次平面条件');self.config_picker(b)
        f=ttk.Frame(b);f.pack(fill='x');self.plane_combo=self.field(f,'测试面编号',self.plane_var,0,values=['1']);self.plane_combo.bind('<<ComboboxSelected>>',self.plane_selected);self.field(f,'实测垂直距离（所选长度单位）',self.actual_var,0,2)
        self.angle_combo=self.field(f,'标签角度 (°)',self.angle_var,1,values=['0','-15','15','-30','30']);self.angle_combo.bind('<<ComboboxSelected>>',self.plane_angle_selected);ttk.Checkbutton(f,text='已摆好标签角度与实际距离',variable=self.distance_ok).grid(row=1,column=2,columnspan=2,sticky='w');self.plane_hint=LocalizedStringVar(self,);ttk.Label(b,textvariable=self.plane_hint).pack(anchor='w',pady=8)
        self.plane_temperature_rule=LocalizedStringVar(self)
        self.plane_rule_label=ttk.Label(b,textvariable=self.plane_temperature_rule,wraplength=650)
        ttk.Checkbutton(b,text='查看温度判定设置',command=self.toggle_plane_rule).pack(anchor='w')
        b=self.box(p,'当前平面测点与实时结果')
        views=ttk.Frame(b)
        views.pack(fill='x',pady=(0,6))
        for value,label in [('rssi','RSSI'),('temperature','实时温度')]:
            ttk.Radiobutton(views,text=label,value=value,variable=self.plane_view,command=self.show_plane_view).pack(side='left',padx=(0,12))
        self.plane_temperature_count=LocalizedStringVar(self)
        self.plane_count_label=ttk.Label(views,textvariable=self.plane_temperature_count)
        body=ttk.Frame(b)
        body.pack(fill='both',expand=True)
        body.columnconfigure(0,weight=1)
        body.columnconfigure(1,weight=1)
        self.measure_canvas=tk.Canvas(body,width=400,height=390,bg='white',highlightthickness=0)
        self.measure_canvas.grid(row=0,column=0,sticky='nsew',padx=(0,10))
        self.measure_canvas.bind('<Configure>',lambda e:self.draw_grid('measure'))
        self.measure_canvas.bind('<Button-1>',self.measure_click)
        self.plane_rssi_panel=ttk.Frame(body)
        self.plane_rssi_panel.grid(row=0,column=1,sticky='nsew')
        cols=[('node','测点'),('rssi','RSSI均值'),('n','读取数'),('gap','最大未读s')]
        self.live_tree=self.tree(self.plane_rssi_panel,cols,13)
        for key,_ in cols:self.live_tree.column(key,width=78,minwidth=65)
        self.plane_temp_panel=ttk.Frame(body)
        self.plane_temp_panel.grid(row=0,column=1,sticky='nsew')
        self.plane_temp_panel.grid_remove()
        self.plane_temp_title=LocalizedStringVar(self)
        self.plane_temp_detail=LocalizedStringVar(self)
        ttk.Label(self.plane_temp_panel,textvariable=self.plane_temp_title).pack(anchor='w')
        ttk.Label(self.plane_temp_panel,textvariable=self.plane_temp_detail,wraplength=345).pack(anchor='w',pady=(3,5))
        self.plane_temp_canvas=tk.Canvas(self.plane_temp_panel,width=315,height=172,bg='white',highlightthickness=0)
        self.plane_temp_canvas.pack(fill='x')
        self.plane_temp_canvas.bind('<Configure>',lambda e:self.draw_plane_results())
        tiles=ttk.Frame(self.plane_temp_panel)
        tiles.pack(fill='x')
        self.plane_temp_values=[]
        for i,title in enumerate(['首次有效读温','有效温度更新频率','温度更新间隔P95','最长无有效温度','温度超时次数','静态温度标准差']):
            field=ttk.Frame(tiles,padding=(0,5,5,0))
            field.grid(row=i//3,column=i%3,sticky='w')
            ttk.Label(field,text=title,wraplength=95).pack(anchor='w')
            value=tk.StringVar(master=self.root,value='—')
            self.plane_temp_values.append(value)
            ttk.Label(field,textvariable=value).pack(anchor='w')
        actions=ttk.Frame(p);actions.pack(fill='x',pady=8,before=b);ttk.Button(actions,text='开始本次定时采样',style='Primary.TButton',command=self.start_plane).pack(side='left',padx=4);ttk.Button(actions,text='取消本次',command=self.cancel_run).pack(side='left',padx=4);ttk.Button(actions,text='下一角度',command=self.next_angle).pack(side='left',padx=4);ttk.Button(actions,text='下一测试面',command=self.next_plane).pack(side='left',padx=4);ttk.Label(p,textvariable=self.run_status,wraplength=1000).pack(anchor='w',pady=8,before=b)
        self.progress=ttk.Progressbar(p,mode='determinate',maximum=100);self.progress.pack(fill='x',before=b)

    def build_cooling(self):
        p=self.pages[3][1];b=self.box(p,'手动喷洒与温度观察');self.config_picker(b)
        ttk.Label(b,text='沿用第3页选择的平面、实测距离和标签角度。所有已绑定标签分别记录；喷水由现场手动完成。',wraplength=1000).pack(anchor='w',pady=5)
        f=ttk.Frame(b);f.pack(fill='x');self.field(f,'当前环境温度 (℃，每次必填)',self.env_var,0)
        for i,(key,title) in enumerate([('baseline_s','喷洒前基准采集(s)'),('spray_s','计划喷洒时长(s)'),('observe_s','喷洒结束后观察(s)'),('target_drop_c','目标温降(℃)'),('confirm_count','连续有效确认次数')]):
            v=tk.StringVar();self.vars[key]=v;self.field(f,title,v,1+i//2,(i%2)*2)
        self.cool_node=tk.StringVar(value='A1');self.cool_node_combo=self.field(f,'查看标签',self.cool_node,4,values=['A1']);self.cool_node_combo.bind('<<ComboboxSelected>>',lambda e:self.draw_temperature())
        b=self.box(p,'RFID温度曲线（质量合格数据连线，缺口不跨接）');self.temp_canvas=tk.Canvas(b,height=330,bg='white',highlightthickness=0);self.temp_canvas.pack(fill='x');self.temp_canvas.bind('<Configure>',lambda e:self.draw_temperature())
        a=ttk.Frame(p);a.pack(fill='x',pady=6,before=b)
        for title,fn in [('开始基准采集',self.start_cooling),('记录喷洒开始',self.spray_start),('记录喷洒结束',self.spray_end),('结束观察并保存',self.end_run),('取消试验',self.cancel_run),('可选参考CSV',self.import_reference)]:ttk.Button(a,text=title,command=fn).pack(side='left',padx=3)
        ttk.Label(p,textvariable=self.cool_status,wraplength=1050).pack(anchor='w',pady=8,before=b);ttk.Label(p,text='部分标签无基准时允许继续，单独标为“无有效基准”，原始数据全部保留。\n无独立参考温度时，不评价准确性。长时间断读清零连续确认次数，继续观察；超时记为未确认。',wraplength=1050).pack(anchor='w')

    def build_configs(self):
        p=self.pages[4][1]
        b=self.box(p,'已保存的天线配置')
        self.config_tree=self.tree(b,[('id','配置编号'),('name','配置名称'),('ports','启用天线'),('heights','各天线离地高度(m)'),('state','状态')],5)
        self.config_tree.configure(selectmode='browse')
        self.config_tree.bind('<<TreeviewSelect>>',self.load_config_form)
        self.config_tree.tag_configure('archived',foreground='#68788e')
        self.show_archived=tk.BooleanVar(master=self.root,value=False)
        actions=ttk.Frame(b)
        actions.pack(fill='x',pady=(7,0))
        ttk.Checkbutton(actions,text='显示已停用配置',variable=self.show_archived,command=self.refresh_configs).pack(side='left')
        self.use_config_button=ttk.Button(actions,text='选用所选配置',command=self.use_configuration)
        self.use_config_button.pack(side='right')
        self.config_action=LocalizedStringVar(self,value='删除所选配置')
        self.remove_config_button=ttk.Button(actions,textvariable=self.config_action,command=self.remove_configuration)
        self.remove_config_button.pack(side='right',padx=6)
        ttk.Label(b,text='已有采样记录的配置可停用，并保留历史结果。').pack(anchor='w',pady=(5,0))
        b=self.box(p,'安装参数（Y为距离方向，Z为离地高度）')
        self.config_editor_title=LocalizedStringVar(self,value='新配置')
        ttk.Label(b,textvariable=self.config_editor_title).grid(row=0,column=2,columnspan=5,sticky='w')
        self.field(b,'配置名称',self.config_name,0,width=25)
        for j,t in enumerate(['天线','启用','X','Y','离地高度','朝向°','俯仰°']):ttk.Label(b,text=t).grid(row=1,column=j,padx=6)
        self.ant_fields={}
        for i in range(1,4):
            on=tk.BooleanVar(value=i==1);vals={k:tk.StringVar(value=str(v)) for k,v in dict(x_m=0,y_m=0,z_m=100+(i-1)*30,yaw_deg=0,pitch_deg=0).items()};self.ant_fields[i]=(on,vals);ttk.Label(b,text=f'Ant{i}').grid(row=i+1,column=0);ttk.Checkbutton(b,variable=on).grid(row=i+1,column=1)
            for j,k in enumerate(['x_m','y_m','z_m','yaw_deg','pitch_deg'],2):ttk.Entry(b,textvariable=vals[k],width=12).grid(row=i+1,column=j,padx=5,pady=7)
        ttk.Label(b,text='位置使用第2页选择的cm/m。已有采样记录的安装参数请另存为新配置。',wraplength=850).grid(row=5,column=0,columnspan=7,sticky='w',pady=8)
        buttons=ttk.Frame(b)
        buttons.grid(row=6,column=0,columnspan=7,sticky='e')
        self.update_config_button=ttk.Button(buttons,text='保存修改',command=self.update_configuration)
        self.update_config_button.pack(side='left',padx=5)
        ttk.Button(buttons,text='保存为新配置并选用',style='Primary.TButton',command=self.save_config).pack(side='left')
        ttk.Checkbutton(b,text='报告显示名称（可选）',command=self.toggle_configuration_names).grid(row=7,column=0,columnspan=7,sticky='w',pady=(5,0))
        self.config_names_panel=ttk.Frame(b)
        self.config_names_panel.grid(row=8,column=0,columnspan=7,sticky='ew')
        self.config_name_vars={lang:tk.StringVar(master=self.root) for lang in ('en','ja')}
        for row,(lang,label) in enumerate([('en','英文显示名称'),('ja','日文显示名称')]):
            self.field(self.config_names_panel,label,self.config_name_vars[lang],row,width=37)
        self.save_config_names_button=ttk.Button(self.config_names_panel,text='保存显示名称',command=self.save_configuration_names)
        self.save_config_names_button.grid(row=2,column=1,sticky='e')
        self.config_names_panel.grid_remove()
        self.config_detail=LocalizedStringVar(self,value='先保存至少一套配置，再开始第3或第6页试验。')
        ttk.Label(p,textvariable=self.config_detail,wraplength=1000).pack(anchor='w',pady=12)
        b=self.box(p,'当前平面与角度的配置对比（有效完整采样）');self.compare_tree=self.tree(b,[('cfg','配置'),('n','重复数'),('rate','通过率'),('query','查询读取率'),('temp','单标签平均温度更新Hz'),('gap','最差未读s'),('status','结论')],5)

    def build_dynamic(self):
        p=self.pages[5][1];b=self.box(p,'动态通过条件');self.config_picker(b);f=ttk.Frame(b);f.pack(fill='x')
        self.vars['target_speed_mps']=tk.StringVar()
        self.vars['track_m']=tk.StringVar()
        self.vehicle_target_entry=self.field(f,'目标速度(m/s)',self.vars['target_speed_mps'],0)
        self.field(f,'测量区长度(m)',self.vars['track_m'],1)
        self.dynamic_distance=tk.StringVar(value='2.0');self.field(f,'标签—天线垂直距离(m)',self.dynamic_distance,0,2)
        ttk.Label(b,text='起终点使用同一车上参考点；进入起点前先匀速，过终点后再减速。',wraplength=850).pack(anchor='w',pady=8)
        vehicle_box=self.box(p,'车辆速度（无水实验）')
        controls=ttk.Frame(vehicle_box)
        controls.pack(fill='x')
        self.vehicle_buttons={}
        for key,title,action in [
            ('connect','连接模拟车端',self.connect_vehicle),
            ('disconnect','断开车端',self.disconnect_vehicle),
            ('apply','应用设速',self.apply_vehicle_target),
            ('move','模拟起步',lambda:self.simulate_vehicle_motion(True)),
            ('stop','模拟停车',lambda:self.simulate_vehicle_motion(False)),
        ]:
            button=ttk.Button(controls,text=title,command=action)
            button.pack(side='left',padx=4)
            self.vehicle_buttons[key]=button
        self.vehicle_status=LocalizedStringVar(self)
        self.vehicle_notice=LocalizedStringVar(self)
        ttk.Label(vehicle_box,textvariable=self.vehicle_status,wraplength=850).pack(anchor='w',pady=(8,2))
        ttk.Label(vehicle_box,textvariable=self.vehicle_notice,wraplength=850).pack(anchor='w')
        a=ttk.Frame(p);a.pack(fill='x',pady=10);ttk.Button(a,text='开始一次通过（空格）',style='Primary.TButton',command=self.start_dynamic).pack(side='left',padx=5);ttk.Button(a,text='结束并计算（空格）',command=self.end_run).pack(side='left',padx=5);ttk.Button(a,text='取消本次',command=self.cancel_run).pack(side='left',padx=5);ttk.Label(p,textvariable=self.run_status).pack(anchor='w',pady=8)
        b=self.box(p,'逐次通过记录');self.dynamic_tree=self.tree(b,[('id','试验'),('cfg','配置'),('target','目标m/s'),('actual','实测m/s'),('source','速度来源'),('time','时长s'),('rate','合格标签率'),('result','结果')],13)

    def build_report(self):
        p=self.pages[6][1];a=ttk.Frame(p);a.pack(fill='x',pady=8)
        for title,fn in [('更新并打开交互HTML报告',self.open_report),('打开数据文件夹',self.open_folder),('导出全部CSV与JSON',self.export)]:ttk.Button(a,text=title,command=fn,style='Primary.TButton' if 'HTML' in title else 'TButton').pack(side='left',padx=4)
        ttk.Label(p,textvariable=self.folder_var,wraplength=1000).pack(anchor='w',pady=8);ttk.Label(p,text='空间图支持旋转、缩放、点选详情和PNG导出；未测、未读到、样本不足分别标记。插值仅用于二维面内并标为估计。',wraplength=1000).pack(anchor='w',pady=8)
        self.results_tree=self.tree(p,[('id','试验'),('mode','模式'),('cfg','天线配置'),('plane','平面'),('d','实际距离m'),('angle','标签角度'),('env','环境℃'),('status','状态'),('result','结果')],15)

    def log(self,text):
        self.log_widget.configure(state='normal');self.log_entries.append((time.strftime('%H:%M:%S'),str(text)));self.log_entries=self.log_entries[-500:];self.log_widget.insert('end',self.log_entries[-1][0]+' '+self.tr(text)+'\n');self.log_widget.see('end');self.log_widget.configure(state='disabled')
    def factor(self):return .01 if self.unit_var.get()=='cm' else 1.
    def fmt(self,value,n=2):return '—' if value is None else f'{value:.{n}f}'
    def populated_var(self,k,v):
        if k in self.vars:self.vars[k].set(str(v*100 if k in ('required_tag_rate','required_pass_rate') else ','.join(str(a) for a in v) if k=='angles' else v))
    def populate(self):
        self.unit_var.set(self.project.data.get('unit','cm'));self.unit=self.unit_var.get();g=self.project.geometry;fac=self.factor();self.project_name.set(self.project.data['name']);self.notes.set(self.project.data['note'])
        self.populate_geometry()
        for k,v in self.project.settings.items():self.populated_var(k,v)
        self.angle_combo.configure(values=[str(a) for a in self.project.settings['angles']]);self.angle_var.set(str(self.project.settings['angles'][0]))
        for port,(on,vals) in self.ant_fields.items():
            on.set(port==1)
            for k,v in vals.items():v.set(f'{(1+.3*(port-1))/fac:g}' if k=='z_m' else '0')
        self.refresh_configs();self.load_config_form();self.draw_grid('binding');self.draw_grid('measure');self.refresh_plan_hint();self.refresh_ports();self.refresh_results()
    def populate_geometry(self):
        g=self.project.geometry;fac=self.factor()
        for key,v in g.to_dict().items():self.geo_vars[key].set(f'{v/fac:g}' if key not in ('columns','rows','planes') else str(v))
        self.plane_combo.configure(values=[str(i+1) for i in range(g.planes)]);self.plane_var.set('1');self.actual_var.set(f'{g.first_distance_m/fac:g}')
        self.refresh_layout_details(reset_cooling=True)
    def refresh_layout_details(self,reset_cooling=False):
        g=self.project.geometry;fac=self.factor()
        active=[n['node'] for n in self.project.active_nodes()]
        self.cool_node_combo.configure(values=active)
        if reset_cooling or self.cool_node.get() not in active:
            self.cool_node.set(active[0])
        count=f'{len(active)}枚标签'
        if self.project.empty_nodes:
            count+=f' · {len(self.project.empty_nodes)} 个空位'
        self.geometry_hint.set(f'{count}；点阵宽 {(g.columns-1)*g.horizontal_m/fac:g}、高 {(g.rows-1)*g.vertical_m/fac:g} {self.unit}；距离：'+', '.join(f'{d/fac:g}' for d in g.distances())+' '+self.unit)
    def ensure_idle(self):
        if self.active:raise ValueError('请先结束或取消当前试验')
    def ensure_unrecorded(self):
        self.ensure_idle()
        if self.session and self.session.runs():raise ValueError('已有试验记录。请先点击“新实验（沿用设置）”，再修改固定条件或绑定。旧记录保留。')
    def collect_settings(self):
        s=copy.deepcopy(self.project.settings)
        for k,v in self.vars.items():
            if k=='angles':s[k]=[number(a,-180,180) for a in re.split(r'[,，、;；\s]+',v.get().strip()) if a]
            elif k=='rotation_axis':s[k]=v.get()
            else:s[k]=number(v.get())/(100 if k in ('required_tag_rate','required_pass_rate') else 1)
        from model import validate_settings
        return validate_settings(s)
    def check_settings(self):
        s=self.collect_settings()
        if self.worker and s['reads_per_visit']!=self.project.settings['reads_per_visit']:raise ValueError('改变读取次数前请先断开读写器')
        if self.session and self.session.runs() and any(s[k]!=self.project.settings[k] for k in s if k!='target_speed_mps'):raise ValueError('固定评价条件已锁定，请另建实验后修改；目标速度可逐次改变')
        self.project.data['settings']=s;self.project.data['name']=self.project_name.get().strip() or '平面实验';self.project.data['note']=self.notes.get().strip();return s
    @guarded
    def apply_settings(self):
        self.ensure_idle();self.check_settings();self.angle_combo.configure(values=[str(a) for a in self.project.settings['angles']]);self.save_current();self.refresh_plan_hint();self.log('公共设置已保存')
    @guarded
    def apply_geometry(self):
        self.ensure_unrecorded();f=self.factor();data={k:(integer(v.get(),1,1000) if k in ('columns','rows','planes') else number(v.get())*f) for k,v in self.geo_vars.items()};g=Geometry(**data).validate()
        old=self.project.geometry;shape_changed=(g.columns,g.rows)!=(old.columns,old.rows)
        if shape_changed and (self.project.data['bindings'] or self.project.empty_nodes or self.project.node_labels):
            prompt='列数或行数改变。清空绑定和空位设置？' if self.project.empty_nodes else '列数或行数改变。清空绑定并按新的点阵重新登记？'
            if self.project.node_labels:
                prompt='列数或行数改变。清空绑定、空位和标签编号？'
            if not messagebox.askyesno(self.tr('重新设置点阵'),self.tr(prompt),parent=self.root):return
        self.project.replace_geometry(g,clear_bindings=shape_changed);self.project.data['unit']=self.unit_var.get();self.selected_slot=self.project.active_nodes()[0]['slot'];self.save_current();self.populate()
    @guarded
    def change_unit(self,event=None):
        old=self.unit;new=self.unit_var.get()
        if old==new:return
        f=(.01 if old=='cm' else 1)/( .01 if new=='cm' else 1)
        for key,var in self.geo_vars.items():
            if key not in ('columns','rows','planes'):var.set(f'{number(var.get())*f:g}')
        self.actual_var.set(f'{number(self.actual_var.get())*f:g}')
        for _,vals in self.ant_fields.values():
            for k in ['x_m','y_m','z_m']:vals[k].set(f'{number(vals[k].get())*f:g}')
        self.unit=new;self.project.data['unit']=new;self.save_current()
    def save_current(self):
        if self.session:self.session.save_project(self.project.data)
        atomic_json(ROOT/'last_project.json',self.project.data)
    @guarded
    def save_project_dialog(self):
        self.ensure_idle();self.check_settings();p=filedialog.asksaveasfilename(defaultextension='.json',initialfile='project.json',parent=self.root)
        if p:atomic_json(p,self.project.data)
    @guarded
    def load_project(self):
        self.ensure_idle();p=filedialog.askopenfilename(filetypes=[(self.tr('项目JSON'),'*.json')],parent=self.root)
        if not p:return
        project=Project(json.loads(Path(p).read_text(encoding='utf-8')));self.disconnect()
        if self.session:self.session.close()
        self.session=None;self.report_path=None;self.project=project;self.selected_slot=project.active_nodes()[0]['slot']
        self.reset_configuration_selection()
        self.populate();self.save_current()
    @guarded
    def new_session(self):
        self.ensure_idle();s=self.collect_settings()
        if self.worker and s['reads_per_visit']!=self.project.settings['reads_per_visit']:raise ValueError('先断开设备，再改变读取次数')
        self.release_vehicle()
        if self.session:
            self.project.note_configuration_use(r['conditions']['config']['id'] for r in self.session.runs())
            self.export_data();self.session.close()
        self.session=None;self.report_path=None;self.project.data['settings']=s;self.project.data['name']=self.project_name.get().strip() or '平面实验';self.project.validate();self.make_session();self.refresh_results();self.refresh_plan_hint();self.log('已新建实验，沿用点阵、绑定及配置；固定条件可重新设置。')
    def make_session(self):
        if self.session:return
        stamp=datetime.now().strftime('%Y%m%d_%H%M%S_%f');path=self.data_root/(('demo_' if self.demo else 'exp_')+stamp)
        self.session=Session(path,self.project.data,self.demo);self.session.save_project(self.project.data);self.folder_var.set(str(path));self.save_current()
    @guarded
    def restore(self):
        self.ensure_idle();path=filedialog.askdirectory(title=self.tr('选择含session.sqlite3的实验目录'),parent=self.root)
        if not path:return
        path=Path(path)
        if not (path/'session.sqlite3').is_file():raise ValueError('该目录没有session.sqlite3')
        project=Project(json.loads((path/'project.json').read_text(encoding='utf-8')));self.disconnect()
        if self.session:self.session.close()
        self.session=Session(path);self.project=project
        self.project.note_configuration_use(r['conditions']['config']['id'] for r in self.session.runs())
        self.demo=bool(self.session.metadata['demo']);self.mode_var.set('演示模式' if self.demo else '真实设备');self.mode_label.configure(text=self.tr('DEMO 示例数据' if self.demo else '真实设备模式'));self.selected_slot=project.active_nodes()[0]['slot'];self.folder_var.set(str(path))
        self.reset_configuration_selection()
        self.populate();self.export_data();self.log('已恢复设置、绑定和已完成记录；意外退出的在途试验标记INTERRUPTED，须重新采集。')
    def refresh_ports(self):
        try:
            from serial.tools import list_ports
            ports=[p.device for p in list_ports.comports()]
        except ImportError:ports=[]
        self.port_combo.configure(values=ports)
    @guarded
    def change_mode(self):
        wanted=self.mode_var.get()=='演示模式'
        if wanted==self.demo:return
        if self.worker or (self.session and self.session.runs()):
            self.mode_var.set('演示模式' if self.demo else '真实设备');raise ValueError('切换模式前断开设备，并另建实验目录，真实数据与演示数据不能混用')
        self.release_vehicle()
        if self.session:self.session.close();self.session=None
        self.demo=wanted;self.mode_label.configure(text=self.tr('DEMO 示例数据' if self.demo else '真实设备模式'));self.refresh_vehicle()
    @guarded
    def connect(self):
        self.ensure_idle()
        if self.worker:return
        self.check_settings();self.events=queue.Queue();cfg=self.selected_config(optional=True);ports=[a['port'] for a in cfg['antennas']] if cfg else [1]
        if self.demo:self.worker=DemoWorker(self.events,self.project.settings['reads_per_visit'])
        else:
            port=self.port_var.get().strip()
            if not port:raise ValueError('请先选择读写器串口')
            self.worker=ReaderWorker(port,set(),True,self.project.settings['reads_per_visit'],self.events,ports)
        self.worker.set_active_antennas(ports);self.worker.start();self.status.set('连接/初始化中，硬件模式请将目标标签放近供校准');self.ready=False
    @guarded
    def disconnect(self):
        self.ensure_idle()
        if self.worker:
            self.worker.stop_requested.set();self.worker.join(timeout=2)
            if self.worker.is_alive():raise ValueError('读写器线程仍在退出，请稍后再连接')
        self.release_vehicle()
        self.worker=None;self.ready=False;self.status.set('设备已断开')
    def selected_config(self,optional=False):
        cfg=self.project.get_configuration(self.cfg_var.get())
        if cfg and cfg.get('archived'):cfg=None
        if cfg is None and not optional:raise ValueError('请在第5页建立并选择天线配置')
        return cfg

    def reset_configuration_selection(self):
        self.cfg_var.set('')
        self.install_ok.set(False)
        self.config_tree.selection_remove(*self.config_tree.selection())
        self.config_name.set('单天线正对')
        for var in self.config_name_vars.values():var.set('')

    def edited_configuration(self):
        sel=self.config_tree.selection()
        return self.project.get_configuration(sel[0]) if sel else None

    def refresh_configs(self):
        configs=self.project.data['configurations'] if self.show_archived.get() else self.project.active_configurations
        visible={c['id'] for c in configs}
        for item in self.config_tree.get_children():
            if item not in visible:self.config_tree.delete(item)
        for cfg in configs:
            config_id=cfg['id']
            archived=cfg.get('archived')
            state='已停用' if archived else '已使用' if cfg.get('used') else '未使用'
            values=(config_id,cfg['name'],' + '.join(f"Ant{a['port']}" for a in cfg['antennas']),
                    ', '.join(f"Ant{a['port']}:{a['z_m']:g}" for a in cfg['antennas']),self.tr(state))
            tags=('archived',) if archived else ()
            if self.config_tree.exists(config_id):
                self.config_tree.item(config_id,values=values,tags=tags)
            else:
                self.config_tree.insert('','end',iid=config_id,values=values,tags=tags)
        enabled=[c['id'] for c in self.project.active_configurations]
        for w in self.config_pickers:w.configure(values=enabled)
        if self.cfg_var.get() not in enabled:
            self.cfg_var.set('')
            self.install_ok.set(False)
            self.config_detail.set('请选择要用于采样的天线配置')
        self.update_config_buttons()

    def update_config_buttons(self):
        cfg=self.edited_configuration()
        self.config_editor_title.set(f'安装参数 · {cfg["id"]}' if cfg else '新配置')
        archived=bool(cfg and cfg.get('archived'))
        used=bool(cfg and cfg.get('used'))
        self.config_action.set('重新启用所选配置' if archived else '停用所选配置' if used else '删除所选配置')
        self.remove_config_button.configure(state='normal' if cfg else 'disabled')
        self.use_config_button.configure(state='normal' if cfg and not archived else 'disabled')
        self.update_config_button.configure(state='normal' if cfg and not used and not archived else 'disabled')
        self.save_config_names_button.configure(state='normal' if cfg else 'disabled')
    @guarded
    def config_selected(self,event=None):
        if self.active:self.cfg_var.set(self.active['conditions']['config']['id'])
        self.ensure_idle();self.install_ok.set(False);cfg=self.selected_config();self.config_detail.set(f'配置 {cfg["id"]} · {cfg["name"]}：'+'；'.join(f"Ant{a['port']} 高度{a['z_m']:g}m，朝向{a['yaw_deg']:g}°，俯仰{a['pitch_deg']:g}°" for a in cfg['antennas']))
        if self.worker:self.worker.set_active_antennas([a['port'] for a in cfg['antennas']])
        self.refresh_plan_hint();self.draw_grid('measure')
    def load_config_form(self,event=None):
        cfg=self.edited_configuration()
        self.update_config_buttons()
        if not cfg:return
        self.config_name.set(cfg['name']);f=self.factor()
        for port,(on,vals) in self.ant_fields.items():
            a=next((a for a in cfg['antennas'] if a['port']==port),None);on.set(a is not None)
            if a:
                for k,v in vals.items():v.set(f"{a[k]/f if k in ('x_m','y_m','z_m') else a[k]:g}")
        for lang,var in self.config_name_vars.items():var.set(cfg.get('display_names',{}).get(lang,''))

    @guarded
    def use_configuration(self):
        self.ensure_idle()
        cfg=self.edited_configuration()
        if cfg and not cfg.get('archived'):
            self.cfg_var.set(cfg['id'])
            self.config_selected()

    def toggle_configuration_names(self):
        if self.config_names_panel.winfo_manager():self.config_names_panel.grid_remove()
        else:self.config_names_panel.grid()

    def collect_configuration(self):
        ants=[];fac=self.factor()
        for port,(on,vals) in self.ant_fields.items():
            if on.get():
                ants.append(dict(port=port,**{k:number(v.get())*(fac if k in ('x_m','y_m','z_m') else 1) for k,v in vals.items()}))
        names={lang:var.get() for lang,var in self.config_name_vars.items()}
        return self.config_name.get(),ants,names

    def persist_configuration(self,select_id=None):
        self.save_current()
        self.refresh_configs()
        if select_id and self.config_tree.exists(select_id):
            self.config_tree.selection_set(select_id)
            self.config_tree.see(select_id)
            self.load_config_form()
        self.refresh_plan_hint()
    @guarded
    def save_config(self):
        self.ensure_idle()
        cfg=self.project.save_configuration(*self.collect_configuration())
        self.cfg_var.set(cfg['id'])
        self.persist_configuration(cfg['id'])
        self.config_selected()
        self.log('新配置已保存，请核对实际安装后勾选确认。')

    @guarded
    def update_configuration(self):
        self.ensure_idle()
        old=self.edited_configuration()
        if not old:raise ValueError('请先选中一套天线配置')
        cfg=self.project.save_configuration(*self.collect_configuration(),config_id=old['id'])
        self.persist_configuration(cfg['id'])
        if self.cfg_var.get()==cfg['id']:self.config_selected()
        self.log('天线配置已更新')

    @guarded
    def save_configuration_names(self):
        self.ensure_idle()
        cfg=self.edited_configuration()
        if not cfg:raise ValueError('请先选中一套天线配置')
        self.project.save_configuration_names(cfg['id'],{lang:var.get() for lang,var in self.config_name_vars.items()})
        self.save_current()
        self.log('报告显示名称已保存')

    @guarded
    def remove_configuration(self):
        self.ensure_idle()
        cfg=self.edited_configuration()
        if not cfg:raise ValueError('请先选中一套天线配置')
        config_id=cfg['id']
        archived=cfg.get('archived')
        if not archived:
            question='停用配置 {0} · {1}？历史结果仍可查看。' if cfg.get('used') else '删除未使用的配置 {0} · {1}？'
            title='停用所选配置' if cfg.get('used') else '删除所选配置'
            if not messagebox.askyesno(self.tr(title),self.tr(question).format(config_id,cfg['name']),parent=self.root):
                return
        outcome=self.project.remove_or_restore_configuration(config_id)
        if outcome!='restored' and self.cfg_var.get()==config_id:
            self.cfg_var.set('')
            self.install_ok.set(False)
            if self.worker:self.worker.set_active_antennas([])
        self.persist_configuration(config_id if outcome=='restored' else None)
        self.log({'archived':'天线配置已停用','restored':'天线配置已重新启用','deleted':'未使用的天线配置已删除'}[outcome])
    @guarded
    def plane_selected(self,event=None):
        if self.active:self.plane_var.set(str(self.active['conditions']['plane']))
        self.ensure_idle();i=integer(self.plane_var.get(),1,self.project.geometry.planes);self.actual_var.set(f'{self.project.geometry.distances()[i-1]/self.factor():g}');self.distance_ok.set(False);self.refresh_plan_hint();self.draw_grid('measure')
    @guarded
    def next_angle(self):
        self.ensure_idle();angles=self.project.settings['angles'];a=number(self.angle_var.get());i=angles.index(a) if a in angles else -1;self.angle_var.set(str(angles[(i+1)%len(angles)]));self.distance_ok.set(False);self.refresh_plan_hint();self.draw_grid('measure')
    @guarded
    def next_plane(self):
        self.ensure_idle();i=integer(self.plane_var.get(),1,self.project.geometry.planes)
        if i==self.project.geometry.planes:self.log('已到最后一个测试面');return
        if self.session:
            needed=len(self.project.active_configurations)*len(self.project.settings['angles'])*self.project.settings['repeats'];have=0
            for cfg in self.project.active_configurations:
                for angle in self.project.settings['angles']:
                    n=sum(r['conditions']['mode']=='plane' and r['conditions']['plane']==i and r['conditions']['config']['id']==cfg['id'] and r['conditions']['angle_deg']==angle and r['status']=='COMPLETE' for r in self.session.runs())
                    have+=min(n,self.project.settings['repeats'])
            if have<needed and not messagebox.askyesno(self.tr('当前面尚有计划未完成'),self.tr(f'本面已完成{have}个采样段，完整计划约{needed}个。仍切换到下一面？'),parent=self.root):return
        self.plane_var.set(str(i+1));self.plane_selected()
    def refresh_plan_hint(self):
        g=self.project.geometry;s=self.project.settings;count=g.planes*len(s['angles'])*max(1,len(self.project.active_configurations))*s['repeats']
        done=0
        if self.session:done=sum(r['status']=='COMPLETE' and r['conditions']['mode']=='plane' and str(r['conditions']['plane'])==self.plane_var.get() and r['conditions']['angle_deg']==float(self.angle_var.get()) and r['conditions']['config']['id']==self.cfg_var.get() for r in self.session.runs())
        self.plane_hint.set(f'当前条件完成 {done}/{s["repeats"]} 次；全计划约 {count} 个采样段、净采样 {count*s["sample_s"]/60:.1f} 分钟（不含移动/调整）。每段同时登记本面所有标签。')
        self.plane_temperature_rule.set('每段 {0} s · P95 ≤ {1} s · 最长未更新 ≤ {2} s · 至少 {3} 条有效温度（第1页设置）'.format(
            f'{s["sample_s"]:g}',f'{s["temperature_p95_s"]:g}',f'{s["temperature_gap_s"]:g}',s['temperature_min_reads']))
        self.draw_plane_results()

    def plane_angle_selected(self,event=None):
        self.distance_ok.set(False)
        self.refresh_plan_hint()

    def toggle_plane_rule(self):
        if self.plane_rule_label.winfo_manager():
            self.plane_rule_label.pack_forget()
        else:
            self.plane_rule_label.pack(anchor='w')

    def show_plane_view(self):
        if self.plane_view.get()=='temperature':
            self.plane_rssi_panel.grid_remove()
            self.plane_temp_panel.grid()
            self.plane_count_label.pack(side='left')
        else:
            self.plane_temp_panel.grid_remove()
            self.plane_rssi_panel.grid()
            self.plane_count_label.pack_forget()
        self.draw_plane_results()

    def plane_display(self):
        if self.active and self.active['conditions']['mode']=='plane':
            return self.current_metrics(), self.active['conditions'], self.active['readings'], True
        if self.session:
            try:
                angle=number(self.angle_var.get())
                distance=number(self.actual_var.get())*self.factor()
            except ValueError:
                return {},{},[],False
            for run in reversed(self.session.runs()):
                c=run['conditions']
                if (run['status']=='COMPLETE' and c['mode']=='plane'
                    and str(c['plane'])==self.plane_var.get() and c['config']['id']==self.cfg_var.get()
                    and c['angle_deg']==angle and math.isclose(c['actual_distance_m'],distance,abs_tol=1e-9)):
                    readings=[]
                    if self.plane_view.get()=='temperature' and 'temperature_pass_count' in (run['result'] or {}):
                        key=(self.session.path,run['id'])
                        if self.plane_history is None or self.plane_history[0]!=key:
                            self.plane_history=(key,self.session.readings(run['id']))
                        readings=self.plane_history[1]
                    return run['result'] or {},c,readings,False
        return {},{},[],False

    def draw_plane_results(self,display=None):
        result,conditions,readings,running=self.plane_display() if display is None else display
        tags=result.get('tags',{})
        self.draw_grid('measure',tags,running)
        if self.plane_view.get()=='rssi':
            self.live_tree.delete(*self.live_tree.get_children())
            for node,m in tags.items():
                self.live_tree.insert('','end',values=(node,self.fmt(m['rssi_mean']),m['reads'],self.fmt(m['max_no_read_s'])))
            return
        self.draw_plane_temperature(result,conditions,readings,running)

    def draw_plane_temperature(self,result,conditions,readings,running):
        c=self.plane_temp_canvas
        c.delete('all')
        node=self.selected_node
        self.plane_temp_title.set(f'{node or "空位"} 温度曲线')
        tags=result.get('tags',{})
        m=tags.get(node,{}).get('temperature_stability')
        if not m:
            text='该轮没有测温稳定性统计' if tags else '开始采样后显示实时温度'
            if node is None:
                text='空位'
            self.plane_temperature_count.set('')
            self.plane_temp_detail.set(text)
            for value in self.plane_temp_values:value.set('—')
            return
        if running:
            fresh=sum(t['temperature_stability']['state']=='CURRENT' for t in tags.values())
            self.plane_temperature_count.set(f'当前温度有效且未超时 {fresh}/{len(tags)} 枚')
            state=self.tr(m['state'])
            detail=state if m['last_c'] is None else self.tr(f'最近有效 {m["last_c"]:.1f} °C · {m["age_s"]:.1f} s 前')+' · '+state
        else:
            self.plane_temperature_count.set(f'测温稳定性通过 {result["temperature_pass_count"]}/{len(tags)} 枚')
            detail=self.tr(m['status'])
            if m['last_c'] is not None:
                detail+=' · '+self.tr(f'最近有效 {m["last_c"]:.1f} °C')
        self.plane_temp_detail.set(detail)
        for value,key,unit in zip(self.plane_temp_values,
                ('first_s','update_hz','p95_s','max_gap_s','timeout_count','stddev_c'),
                ('s','Hz','s','s','','°C')):
            x=m[key]
            value.set('—' if x is None else str(x) if key=='timeout_count' else f'{x:.2f} {unit}')

        settings=conditions['settings']
        elapsed=result['duration_s']
        end=max(elapsed,10.)
        start=max(0.,end-30.) if running else 0.
        epc=tags[node]['epc']
        readings=sorted((r for r in readings if r['epc']==epc and 0<=r['t']<=elapsed and temp_valid(r,settings)),key=lambda r:r['t'])
        visible=[r for r in readings if r['t']>=start]
        temps=[r['temperature'] for r in visible]
        low,high=(min(temps)-.15,max(temps)+.15) if temps else (0.,1.)
        left,right,top,bottom=43,max(c.winfo_width(),230)-18,17,146
        def px(t):return left+(t-start)/(end-start)*(right-left)
        def py(temp):return bottom-(temp-low)/(high-low)*(bottom-top)
        times=[0.,*(r['t'] for r in readings),elapsed]
        limit=settings['temperature_gap_s']
        for a,b in zip(times,times[1:]):
            after=max(start,a+limit)
            if b>after:c.create_rectangle(px(after),top,px(b),bottom,fill='#fff2de',outline='')
        c.create_text(12,10,text='°C',fill='#536784')
        if temps:
            for temp in (low,(low+high)/2,high):
                c.create_line(left,py(temp),right,py(temp),fill='#dae3ef')
                c.create_text(left-3,py(temp),text=f'{temp:.1f}',anchor='e',fill='#536784')
        for i in range(4):
            t=start+(end-start)*i/3
            c.create_text(px(t),bottom+12,text=f'{t:.1f}s',fill='#536784')
        previous=None
        for row in visible:
            x,y=px(row['t']),py(row['temperature'])
            if previous and row['t']-previous['t']<=limit:
                c.create_line(px(previous['t']),py(previous['temperature']),x,y,fill='#1764ed',width=2)
            c.create_oval(x-2,y-2,x+2,y+2,fill='#1764ed',outline='')
            previous=row

    def draw_grid(self,which,metrics=None,running=False):
        c=self.bind_canvas if which=='binding' else self.measure_canvas;c.delete('all');g=self.project.geometry;nodes=self.project.layout_nodes();w=max(c.winfo_width(),400);h=max(c.winfo_height(),390);cw=(w-45)/g.columns;ch=(h-40)/g.rows
        vacancies=self.project.empty_nodes
        custom_labels=bool(self.project.node_labels)
        bound_count=len(self.project.data['bindings']);target_count=len(nodes)-len(vacancies)
        selected=self.selected_node or '空位'
        if vacancies:
            self.bind_count.set(f'已绑定 {bound_count}/{target_count} · 空位 {len(vacancies)} · 当前 {selected}')
        else:
            self.bind_count.set(f'已绑定 {bound_count}/{target_count} · 当前 {selected}')
        if metrics is None:
            metrics={}
            if which=='measure':
                result,_,_,running=self.plane_display()
                metrics=result.get('tags',{})
        temperature_view=which=='measure' and self.plane_view.get()=='temperature'
        for n in nodes:
            node=n['node'];slot=n['slot'];xx=35+n['column']*cw;yy=25+n['row']*ch
            vacant=slot in vacancies;chosen=slot==self.selected_slot
            outline='#1764ed' if chosen else '#bdc9d8'
            if vacant and custom_labels:
                x,y=xx+cw/2,yy+ch/2
                radius=5 if chosen else 2.5
                c.create_oval(x-radius,y-radius,x+radius,y+radius,fill='#9baabc',outline=outline)
                continue
            m=metrics.get(node)
            temperature_cell=temperature_view and not vacant
            color='#fff2de' if custom_labels and which=='binding' else '#dce1e8'
            subtitle='未绑定' if which=='binding' else '未测'
            if vacant:color='#f5f7fa';subtitle='空位'
            elif which=='binding' and node in self.project.data['bindings']:color='#e0f4df';subtitle='…'+self.project.data['bindings'][node][-6:]
            elif temperature_cell:
                t=(m or {}).get('temperature_stability')
                if t:
                    value='—' if t['last_c'] is None else f'{t["last_c"]:.1f} °C'
                    timed_out=t['state'] in ('TEMP_VALUE_MISSING','TEMP_TAG_MISSING')
                    if running and timed_out:color='#fff2de';subtitle=f'超时 {t["age_s"]:.1f} s'
                    elif running and t['state']=='CURRENT':color='#e8f5eb';subtitle=f'{t["age_s"]:.1f} s 前'
                    elif running:subtitle='等待有效温度'
                    else:
                        subtitle=self.tr(t['status'])
                        color={'PASS':'#e8f5eb','FAIL':'#fff2de','NO_VALID_TEMP':'#fff2de'}.get(t['status'],color)
                else:value='—'
            elif m:
                if m['rssi_mean'] is None:color='#dce1e8';subtitle='未读到'
                else:
                    q=max(0,min(1,m['rssi_mean']/31));color=f'#{int(224-160*q):02x}{int(238-100*q):02x}ff';subtitle=f'{m["rssi_mean"]:.1f} ({m["reads"]}条)'
            c.create_rectangle(xx+2,yy+2,xx+cw-3,yy+ch-3,fill=color,outline=outline,width=3 if chosen else 1)
            c.create_text(xx+cw/2,yy+ch*(.24 if temperature_cell else .32),text=node,fill='#66758a' if vacant else '#20334f',font=('Heiti SC',max(8,min(13,int(ch*.2))),'bold'))
            if temperature_cell:
                c.create_text(xx+cw/2,yy+ch*.51,text=value,fill='#62748b' if t and (timed_out or t['last_c'] is None) else '#20334f',font=('Heiti SC',max(7,min(12,int(ch*.18)))))
            c.create_text(xx+cw/2,yy+ch*(.77 if temperature_cell else .66),text=self.tr(subtitle),font=('Heiti SC',max(7,min(11,int(ch*.17)))))
        factor=self.factor()
        for i in range(g.columns):
            heading=f'{nodes[i]["x_m"]/factor:g}' if custom_labels else chr(65+i)
            c.create_text(35+(i+.5)*cw,12,text=heading)
        for i in range(g.rows):
            heading=f'{nodes[i*g.columns]["z_m"]/factor:g}' if custom_labels else str(i+1)
            c.create_text(15,25+(i+.5)*ch,text=heading)
        if custom_labels:
            c.create_text(15,12,text=self.unit_var.get())
    def click_node(self,event,canvas,include_empty=False):
        g=self.project.geometry;cw=(max(canvas.winfo_width(),400)-45)/g.columns;ch=(max(canvas.winfo_height(),390)-40)/g.rows;col=int((event.x-35)//cw);row=int((event.y-25)//ch)
        if 0<=col<g.columns and 0<=row<g.rows:
            slot=g.nodes()[row*g.columns+col]['node']
            if slot in self.project.empty_nodes and not include_empty:
                return
            self.selected_slot=slot
            if self.selected_node is not None:
                self.cool_node.set(self.selected_node)
    def bind_click(self,event):
        if self.active:return
        previous=self.selected_slot
        self.click_node(event,self.bind_canvas,include_empty=True)
        if previous!=self.selected_slot:
            self.stop_binding_scan()
        self.epc_var.set(self.project.data['bindings'].get(self.selected_node,''));self.draw_grid('binding')
    def measure_click(self,event):self.click_node(event,self.measure_canvas);self.draw_plane_results();self.draw_temperature()
    @guarded
    def scan_binding(self):
        self.ensure_unrecorded()
        if self.selected_node is None:raise ValueError('空位不能绑定标签')
        if not self.ready:raise ValueError('先连接读写器并等待扫描就绪')
        self.epc_var.set('');self.binding_scan_t=time.monotonic();self.binding_status.set(f'正在识别 {self.selected_node}：只将本次一枚未绑定标签放近天线')
        if self.demo:self.worker.bind_epc='E282403D'+f'{len(self.project.data["bindings"])+1:016X}'
    @guarded
    def confirm_binding(self):
        self.ensure_unrecorded()
        node=self.selected_node
        if node is None:raise ValueError('空位不能绑定标签')
        self.project.bind(node,self.epc_var.get());self.stop_binding_scan()
        nxt=next((n for n in self.project.active_nodes() if n['node'] not in self.project.data['bindings']),None)
        self.binding_status.set(f'{node}绑定成功，请安装到标记处。'+('下一枚 '+nxt['node'] if nxt else '全部绑定完成'))
        if nxt:self.selected_slot=nxt['slot']
        self.epc_var.set('');self.save_current();self.draw_grid('binding');self.update_demo()
    @guarded
    def unbind(self):
        self.ensure_unrecorded();self.project.data['bindings'].pop(self.selected_node,None);self.save_current();self.draw_grid('binding')
    def stop_binding_scan(self):
        self.binding_scan_t=None
        if isinstance(self.worker,DemoWorker):
            self.worker.bind_epc=None
    @guarded
    def toggle_empty_node(self):
        self.ensure_unrecorded()
        node=self.selected_node
        vacant=node is not None
        self.project.set_node_empty(self.selected_slot,vacant)
        self.stop_binding_scan()
        self.epc_var.set('')
        self.binding_status.set(f'{node} 已标记为空位' if vacant else f'{self.selected_node} 已恢复为标签测点')
        self.refresh_layout_details()
        self.save_current()
        self.draw_grid('binding')
        self.draw_plane_results()
        self.update_demo()
    @guarded
    def demo_bindings(self):
        self.ensure_unrecorded()
        if not self.demo:raise ValueError('只有演示模式可填充模拟EPC')
        self.project.data['bindings']={n['node']:'E282403D'+f'{i+1:016X}' for i,n in enumerate(self.project.active_nodes())};self.save_current();self.draw_grid('binding');self.update_demo();self.log('已生成模拟绑定；不能用于真实标签试验')
    @guarded
    def check_bindings(self):
        if not self.ready:raise ValueError('请先连接设备')
        self.update_demo();now=time.monotonic();seen={e for e,v in self.presence.items() if v[-1]>now-3};missing=[n for n,e in self.project.data['bindings'].items() if e not in seen];other=seen-set(self.project.data['bindings'].values());self.binding_status.set(f'最近3秒：读到{len(seen & set(self.project.data["bindings"].values()))}/{len(self.project.data["bindings"])}枚；暂未读到：'+(','.join(missing) or '无')+f'；未登记EPC {len(other)}枚。');self.log(self.binding_status.source)
    @guarded
    def save_bindings(self):
        self.ensure_idle()
        g=self.project.geometry
        p=filedialog.asksaveasfilename(defaultextension='.json',initialfile=f'bindings_{g.columns}x{g.rows}.json',filetypes=[(self.tr('绑定JSON'),'*.json')],parent=self.root)
        if not p:return
        target=json_filename(p)
        if target!=Path(p) and target.exists():
            if not messagebox.askyesno(self.tr('覆盖绑定表'),self.tr(f'规范化后的文件已存在：{target}。是否覆盖？'),parent=self.root):return
        atomic_json(target,self.project.binding_document())
        self.log(f'绑定表已保存：{target}')
    @guarded
    def load_bindings(self):
        self.ensure_unrecorded();p=filedialog.askopenfilename(title=self.tr('选择绑定表（也可选择扩展名不规范的旧文件）'),filetypes=[(self.tr('所有文件'),'*'),(self.tr('绑定JSON'),'*.json')],parent=self.root)
        if not p:return
        try:d=json.loads(Path(p).read_text(encoding='utf-8-sig'))
        except (ValueError,UnicodeError) as exc:raise ValueError('所选文件不是有效的绑定JSON文件，请检查文件内容') from exc
        candidate=self.project.with_bindings(d);old=self.project.geometry;g=candidate.geometry
        changed=(g.to_dict()!=old.to_dict() or candidate.empty_nodes!=self.project.empty_nodes
                 or candidate.node_labels!=self.project.node_labels)
        if changed or (self.project.data['bindings'] and self.project.data['bindings']!=candidate.data['bindings']):
            prompt=self.tr(f'文件点阵为{g.columns}列×{g.rows}行，共{g.columns*g.rows}个位置、{len(candidate.data["bindings"])}枚已绑定标签。\n当前点阵为{old.columns}列×{old.rows}行。\n是否载入文件中的标签位置参数与绑定？当前设置的首面距离、测试面数量和移动距离将保留。')
            if candidate.empty_nodes:
                prompt+='\n'+self.tr(f'文件含 {len(candidate.empty_nodes)} 个空位。')
            if not messagebox.askyesno(self.tr('载入点阵与绑定表'),prompt,parent=self.root):return
        active=candidate.active_nodes()
        self.project=candidate;self.selected_slot=next((n['slot'] for n in active if n['node'] not in candidate.data['bindings']),active[0]['slot'])
        self.stop_binding_scan();self.epc_var.set('');self.distance_ok.set(False)
        self.populate_geometry();self.save_current();self.draw_grid('binding');self.draw_grid('measure');self.refresh_plan_hint();self.refresh_results();self.update_demo()
        self.binding_status.set(f'绑定表已加载：{len(candidate.data["bindings"])}/{len(active)}枚标签，{g.columns}列×{g.rows}行')
        self.log(self.binding_status.source)
    def update_demo(self,conditions=None):
        if not isinstance(self.worker,DemoWorker):return
        c=conditions
        if c is None:
            c=dict(nodes=[dict(n,epc=self.project.data['bindings'][n['node']]) for n in self.project.active_nodes() if n['node'] in self.project.data['bindings']],actual_distance_m=number(self.actual_var.get())*self.factor(),angle_deg=number(self.angle_var.get()),mode='plane',settings=self.project.settings)
        self.worker.geometry(c['nodes'],c['actual_distance_m'],c['angle_deg'],c['settings']['target_speed_mps'] if c['mode']=='dynamic' else 0)
    def baseline_values(self,now):
        a=self.active;s=a['conditions']['settings'];by={n['epc']:[] for n in a['conditions']['nodes']}
        for r in a['readings']:
            if now-s['baseline_s']<=r['t']<=now and temp_valid(r,s):by[r['epc']].append(r)
        values={}
        for n in a['conditions']['nodes']:
            rr=by[n['epc']]
            if len(rr)>=s['min_reads'] and now-rr[-1]['t']<=s['gap_s']:values[n['node']]=statistics.fmean(r['temperature'] for r in rr)
        return values
    def prepare(self,mode,**extra):
        self.ensure_idle()
        if not self.ready or self.worker is None:raise ValueError('请先连接设备，等待扫描就绪')
        s=self.check_settings()
        if not self.install_ok.get():raise ValueError('请核对天线配置，并勾选“已核对实际天线安装”')
        if mode!='dynamic' and not self.distance_ok.get():raise ValueError('请摆好标签角度与测试距离，并勾选确认')
        cfg=self.selected_config();d=number(self.dynamic_distance.get(),.001,1000) if mode=='dynamic' else number(self.actual_var.get())*self.factor()
        if mode!='dynamic' and self.session:
            existing=[r['conditions']['actual_distance_m'] for r in self.session.runs() if r['status']=='COMPLETE' and r['conditions']['mode']=='plane' and r['conditions']['plane']==int(self.plane_var.get())]
            if existing and abs(existing[0]-d)>1e-9:raise ValueError(f'本测试面已记录实距{existing[0]:g}m，重复和配置对比需保持同一位置；改变实际位置请另建实验')
        c=self.project.snapshot(cfg['id'],self.plane_var.get(),d,self.angle_var.get(),mode,**extra)
        self.make_session();self.session.save_project(self.project.data);self.worker.set_active_antennas([a['port'] for a in cfg['antennas']]);self.update_demo(c)
        if self.demo:self.worker.bind_epc=None;self.worker.spray_at=None
        self.binding_scan_t=None;now=time.monotonic();run_id=self.session.start(c)
        self.active=dict(id=run_id,t0=now,conditions=c,readings=[],polls=[],events=[],stage='BASELINE' if mode=='cooling' else 'ACQUIRE',fault=None)
        self.project.note_configuration_use([cfg['id']])
        self.save_current()
        self.refresh_configs()
        self.session.event(run_id,0,'START',dict(mode=mode));self.run_status.set(f'试验 {run_id} 开始');self.log(f'#{run_id} {mode} / {cfg["id"]} / Y={d:g}m / 标签角度{c["angle_deg"]:g}°')
        return self.active
    @guarded
    def start_plane(self):
        self.prepare('plane')
        self.progress['value']=0
        self.draw_plane_results()
    def refresh_vehicle(self):
        feedback=self.vehicle_feedback
        connected=self.vehicle_worker is not None
        dynamic=bool(self.active and self.active['conditions']['mode']=='dynamic')
        stationary=bool(feedback and feedback['stationary'] and feedback['driver_control'])
        enabled=dict(connect=self.demo and not connected and not self.active,
                     disconnect=connected, apply=connected and stationary and not self.active and self.vehicle_pending is None
                     and not self.vehicle_motion_pending,
                     move=connected and stationary and not self.active and self.vehicle_accepted is not None
                     and self.vehicle_pending is None and not self.vehicle_motion_pending,
                     stop=connected and bool(feedback) and not stationary and not self.vehicle_motion_pending)
        for key,button in self.vehicle_buttons.items():
            button.configure(state='normal' if enabled[key] else 'disabled')
        self.vehicle_target_entry.configure(state='disabled' if dynamic and connected else 'normal')
        if feedback:
            accepted=self.fmt(self.vehicle_accepted,3)
            observed=self.fmt(feedback['speed_mps'],3)
            self.vehicle_status.set(f'模拟反馈 {observed} m/s · 已接受 {accepted} m/s')
        elif connected:
            self.vehicle_status.set('等待模拟车速反馈')
        else:
            self.vehicle_status.set('人工计时 · 模拟车端可连接' if self.demo else '人工计时 · 实车接口待验证')

    @guarded
    def connect_vehicle(self):
        self.ensure_idle()
        if not self.demo or self.vehicle_worker is not None:
            return
        self.vehicle_worker=VehicleWorker(SimulatedVehicle())
        self.vehicle_worker.start()
        self.vehicle_notice.set('')
        self.refresh_vehicle()

    def release_vehicle(self,reason=None):
        worker=self.vehicle_worker
        if worker is None:
            return
        worker.stop_requested.set()
        worker.join(timeout=0.25)
        self.vehicle_worker=None
        self.vehicle_feedback=None
        self.vehicle_accepted=None
        self.vehicle_pending=None
        self.vehicle_motion_pending=False
        self.vehicle_request_id=None
        if reason:
            self.vehicle_notice.set(reason)
        self.refresh_vehicle()

    @guarded
    def disconnect_vehicle(self):
        self.vehicle_fault('车端已断开')

    def vehicle_fault(self,reason):
        active=self.active
        self.release_vehicle(reason)
        if active and active['conditions'].get('vehicle'):
            active['fault']=reason
            self.record('VEHICLE_FAULT',dict(reason=reason))
        elif self.session:
            self.record_vehicle_setup('VEHICLE_DISCONNECTED', reason=reason)

    def record_vehicle_setup(self, kind, **data):
        if self.session:
            timestamp=datetime.now().astimezone().isoformat(timespec='milliseconds')
            self.session.event(None,None,kind,dict(acquired_at=timestamp,source='vehicle_simulated',**data))

    @guarded
    def apply_vehicle_target(self):
        self.ensure_idle()
        worker=self.vehicle_worker
        self.poll_vehicle()
        feedback=self.vehicle_feedback
        if (worker is None or worker is not self.vehicle_worker or self.vehicle_pending is not None
                or self.vehicle_motion_pending or not feedback or not feedback['stationary'] or not feedback['driver_control']):
            raise ValueError('停车并等待车速反馈后再设速')
        target=number(self.vars['target_speed_mps'].get())
        self.make_session()
        request_id=uuid4().hex
        self.record_vehicle_setup('VEHICLE_TARGET_REQUEST',request_id=request_id,speed_mps=target)
        requested_at=time.monotonic()
        worker.request('target',target)
        self.vehicle_request_id=request_id
        self.vehicle_accepted=None
        self.vehicle_pending=requested_at
        self.vehicle_notice.set('等待车端接受设速')
        self.refresh_vehicle()

    @guarded
    def simulate_vehicle_motion(self,moving):
        if moving:
            self.ensure_idle()
        if not self.vehicle_worker or self.vehicle_motion_pending:
            return
        self.vehicle_worker.request('simulate_motion',moving)
        self.vehicle_motion_pending=True
        self.refresh_vehicle()

    def poll_vehicle(self,cutoff=None):
        worker=self.vehicle_worker
        if worker is None:
            return
        active=self.active
        for _ in range(worker.events.maxsize):
            try:
                event=worker.events.get_nowait()
            except queue.Empty:
                break
            if event['kind']=='target_result':
                self.vehicle_pending=None
                self.vehicle_accepted=event['speed_mps'] if event['accepted'] else None
                self.record_vehicle_setup('VEHICLE_TARGET_RESULT',request_id=self.vehicle_request_id,
                                          speed_mps=event['speed_mps'],accepted=event['accepted'])
                self.vehicle_notice.set('车端已接受设速' if event['accepted'] else '车端拒绝设速')
                continue
            previous=self.vehicle_feedback
            self.vehicle_feedback=event
            # The commanded motion transition is acknowledged by changed feedback.
            if previous and previous['stationary']!=event['stationary']:
                self.vehicle_motion_pending=False
            if active and active['conditions'].get('vehicle') and (cutoff is None or event['at']<=cutoff):
                self.session.vehicle_speed(active['id'],event['at']-active['t0'],event['speed_mps'],
                                           event['stationary'],event['driver_control'])
        now=time.monotonic()
        if worker.fault or not worker.is_alive():
            self.vehicle_fault(worker.fault or '车端已断开')
        elif self.vehicle_pending is not None and now-self.vehicle_pending>DEMO_CRITERIA.max_age_s:
            self.vehicle_fault('车端设速回执超时')
        elif now-(self.vehicle_feedback or {'at':worker.created_at})['at']>DEMO_CRITERIA.max_age_s:
            self.vehicle_fault('车速反馈超时')
        self.refresh_vehicle()

    @guarded
    def start_dynamic(self):
        self.ensure_idle()
        worker=self.vehicle_worker
        self.poll_vehicle()
        if worker and not self.vehicle_worker:
            raise ValueError('车端已断开')
        if worker:
            feedback=self.vehicle_feedback
            target=number(self.vars['target_speed_mps'].get())
            if not feedback or not feedback['driver_control'] or feedback['stationary'] or self.vehicle_accepted!=target:
                raise ValueError('请先应用当前目标速度，再模拟起步')
            a=self.prepare('dynamic',vehicle=dict(source='vehicle_simulated',criteria=asdict(DEMO_CRITERIA),
                                                  target_request_id=self.vehicle_request_id))
            seed_t=feedback['at']-a['t0']
            self.session.vehicle_speed(a['id'],seed_t,feedback['speed_mps'],feedback['stationary'],feedback['driver_control'])
        else:
            self.prepare('dynamic')
        self.refresh_vehicle()
        self.show_page(5)
    @guarded
    def start_cooling(self):
        if not self.env_var.get().strip():raise ValueError('请填写本次试验的实测环境温度（℃）')
        env=number(self.env_var.get(),-100,150);self.prepare('cooling',environment_c=env,reference=copy.deepcopy(self.reference));self.show_page(3)
    def record(self,kind,data=None):
        a=self.active;t=time.monotonic()-a['t0'];e=dict(t=t,kind=kind,data=data or {});a['events'].append(e);self.session.event(a['id'],t,kind,data or {});return t
    @guarded
    def spray_start(self):
        a=self.active
        if not a or a['conditions']['mode']!='cooling' or a['stage']!='BASELINE':raise ValueError('请先开始喷洒基准采集')
        self.drain(time.monotonic());now=time.monotonic()-a['t0'];s=a['conditions']['settings']
        if now<s['baseline_s']:raise ValueError('基准采集时间尚未达到设置值')
        baselines=self.baseline_values(now)
        if not baselines:raise ValueError('还没有可用的新鲜基准：请检查测温RSSI、读取条数和间隔，可继续等待或取消')
        missing=[n['node'] for n in a['conditions']['nodes'] if n['node'] not in baselines]
        a['spray_t']=self.record('SPRAY_START',dict(baselines=baselines,no_baseline_nodes=missing,
            baseline_policy=a['conditions']['baseline_policy'],environment_c=a['conditions']['environment_c']));a['stage']='SPRAY'
        if self.demo:self.worker.spray_at=time.monotonic()
        self.log(f'喷洒开始标记；有效基准{len(baselines)}/{len(a["conditions"]["nodes"])}，无基准标签会单独标记。')
    @guarded
    def spray_end(self):
        if not self.active or self.active['stage']!='SPRAY':raise ValueError('请先记录喷洒开始')
        self.active['spray_end']=self.record('SPRAY_END');self.active['stage']='OBSERVE';self.log('喷洒结束已记录；持续观察温度')
    def process_event(self,e):
        kind=e.get('type');now=time.monotonic()
        if kind=='running':self.ready=True;self.status.set('扫描就绪'+(' · DEMO' if self.demo else ''))
        elif kind=='log':self.log(e.get('message',''))
        elif kind=='detection':self.log('天线检测：'+str(e.get('detected')))
        elif kind in ('fatal','stopped'):
            self.ready=False;self.status.set('设备停止 / 错误')
            if self.active:self.active['fault']=e.get('message','读写器意外停止')
            if kind=='fatal':self.log('设备错误：'+e.get('message',''))
        elif kind=='presence':
            for epc in e.get('epcs',[]):
                try:epc=epc_id(epc)
                except ValueError:continue
                self.presence.setdefault(epc,[]).append(e.get('at',now));self.presence[epc]=self.presence[epc][-30:]
        if not self.active:return
        a=self.active;at=e.get('at',now);start=e.get('started_at',at)
        if at<a['t0'] or start<a['t0']:return
        ants={x['port'] for x in a['conditions']['config']['antennas']}
        if kind=='poll' and e['antenna'] in ants:
            p=dict(start_s=start-a['t0'],end_s=at-a['t0'],antenna=e['antenna'],epcs=e.get('epcs',[]),sensor_epcs=e.get('sensor_epcs',e.get('epcs',[])));a['polls'].append(p);self.session.poll(a['id'],p)
        elif kind=='readings' and e['antenna'] in ants:
            expected={n['epc'] for n in a['conditions']['nodes']}
            for epc,r in e.get('readings',{}).items():
                if epc not in expected:continue
                row=dict(t=at-a['t0'],antenna=e['antenna'],epc=epc,rssi=r.get('rssi'),temperature=r.get('temperature'));a['readings'].append(row);self.session.reading(a['id'],row['t'],row['antenna'],epc,row['rssi'],row['temperature'])
    def drain(self,cutoff):
        later=[]
        while True:
            try:e=self.events.get_nowait()
            except queue.Empty:break
            if e.get('at',cutoff)<=cutoff:self.process_event(e)
            else:later.append(e)
        for e in later:self.events.put(e)
    def current_metrics(self):
        a=self.active
        if not a:return {}
        return summarize(a['conditions'],a['readings'],a['polls'],max(time.monotonic()-a['t0'],.001),a['events'])
    @guarded
    def end_run(self,cancel=False,status=None):
        if not self.active:return
        cutoff=time.monotonic();self.poll_vehicle(cutoff);self.drain(cutoff);a=self.active;duration=cutoff-a['t0']
        if a['conditions']['mode']=='dynamic' and duration<.2 and not cancel:raise ValueError('通过时间过短')
        if a['conditions']['mode']=='cooling' and a['stage']=='SPRAY' and not cancel:raise ValueError('请先停止现场喷洒并记录喷洒结束，再结束观察')
        final_status=status or ('INTERRUPTED' if a['fault'] else 'CANCELLED' if cancel else 'COMPLETE')
        samples=self.session.vehicle_speeds(a['id']) if a['conditions'].get('vehicle') else ()
        result=summarize(a['conditions'],a['readings'],a['polls'],duration,a['events'],samples)
        self.session.event(a['id'],duration,'END',dict(status=final_status,reason=a['fault'],stage=a['stage']))
        self.session.finish(a['id'],duration,final_status,result)
        self.active=None
        self.refresh_vehicle()
        if self.demo and self.worker:self.worker.spray_at=None
        if a['conditions']['mode']=='plane' and final_status!='COMPLETE':self.progress['value']=0
        self.run_status.set(f'#{a["id"]} {final_status} / {result["result"]}，数据已保存');self.cool_status.set(self.run_status.source);self.export_data();self.refresh_results();self.refresh_plan_hint();self.log(self.run_status.source)
    def cancel_run(self):self.end_run(cancel=True)
    @guarded
    def import_reference(self):
        self.ensure_idle();p=filedialog.askopenfilename(title=self.tr('可选：相对喷洒开始秒数的参考CSV'),filetypes=[(self.tr('CSV'),'*.csv')],parent=self.root)
        if not p:return
        rows=[];known={n['node'] for n in self.project.active_nodes()}
        with open(p,encoding='utf-8-sig',newline='') as f:
            reader=csv.DictReader(f)
            if not {'time_s','temperature_c','node'}.issubset(reader.fieldnames or []):raise ValueError('参考CSV列名须为 time_s,temperature_c,node；time_s以喷洒开始为0，node如A1。仅显示曲线，不计算准确度。')
            for r in reader:
                if r['node'] not in known:raise ValueError('参考文件包含不存在的测点 '+r['node'])
                rows.append(dict(relative_s=number(r['time_s'],-1e6,1e6),temperature_c=number(r['temperature_c'],-273,1000),node=r['node']))
        if not rows:raise ValueError('参考CSV没有数据')
        self.reference=sorted(rows,key=lambda x:x['relative_s']);self.log(f'已导入{len(rows)}条可选参考曲线，仅供喷洒对照；以喷洒开始为0对齐')
    @guarded
    def export(self):
        self.export_data()
    def export_data(self):
        if not self.session:return
        try:
            self.session.export();self.session.save_project(self.project.data);self.report_path=generate(self.session,self.project.data,language=self.language);self.folder_var.set(str(self.session.path))
        except Exception as e:
            raise RuntimeError(f'原始采样已写入实验数据库，但CSV/报告导出失败：{e}。请保留实验目录并重试导出：{self.session.path}') from e
    @guarded
    def open_report(self):
        if not self.session:raise ValueError('完成第一次采样后生成报告')
        self.export_data()
        if self.report_path:open_path(self.report_path)
    @guarded
    def open_folder(self):
        if not self.session:raise ValueError('还没有实验目录')
        open_path(self.session.path)
    def refresh_results(self):
        if not hasattr(self,'results_tree'):return
        self.results_tree.delete(*self.results_tree.get_children());self.dynamic_tree.delete(*self.dynamic_tree.get_children());self.compare_tree.delete(*self.compare_tree.get_children())
        if not self.session:return
        for item in condition_summaries(self.session.runs()):
            if item['mode']=='plane' and item['angle_deg']==float(self.angle_var.get()) and abs(item['distance_m']-float(self.actual_var.get())*self.factor())<1e-6:
                self.compare_tree.insert('','end',values=(item['config_id'],f"{item['trials']}/{item['required_repeats']}",self.fmt(item['pass_rate']),self.fmt(item['mean_query_read_rate']),self.fmt(item['mean_tag_temperature_hz']),self.fmt(item['worst_gap_s']),self.tr(item['status'])))
        for r in self.session.runs():
            c=r['conditions'];m=r['result'] or {};self.results_tree.insert('','end',values=(r['id'],self.tr(c['mode']),c['config']['id'],c['plane'],f'{c["actual_distance_m"]:.3f}',c['angle_deg'],c.get('environment_c','—'),self.tr(r['status']),self.tr(m.get('result','—'))))
            if c['mode']=='dynamic':self.dynamic_tree.insert('','end',values=(r['id'],c['config']['id'],c['settings']['target_speed_mps'],self.fmt(m.get('actual_speed_mps'),3),self.tr('模拟车速' if c.get('vehicle') else '人工计时'),self.fmt(r['end_s']),self.fmt(m.get('qualified_tag_rate')),self.tr(m.get('result',r['status']))))
    def draw_temperature(self):
        if not hasattr(self,'temp_canvas'):return
        c=self.temp_canvas;c.delete('all');w=max(c.winfo_width(),500);h=330;a=self.active
        if not a or a['conditions']['mode']!='cooling':c.create_text(20,30,text=self.tr('开始基准采集后显示RFID温度曲线；历史曲线请打开HTML报告。'),anchor='w');return
        n=next(n for n in a['conditions']['nodes'] if n['node']==self.cool_node.get());rows=[r for r in a['readings'] if r['epc']==n['epc'] and r['temperature'] is not None]
        if not rows:c.create_text(20,30,text=self.tr('尚未收到该标签温度'),anchor='w');return
        s=a['conditions']['settings'];lo=min(r['temperature'] for r in rows)-.2;hi=max(r['temperature'] for r in rows)+.2;end=max(time.monotonic()-a['t0'],1);xy=lambda r:(55+r['t']/end*(w-90),h-35-(r['temperature']-lo)/(hi-lo)*(h-70));c.create_line(55,25,55,h-35,w-30,h-35,fill='#8d9bac');last=None
        for r in rows:
            x,y=xy(r);valid=temp_valid(r,s);c.create_oval(x-2,y-2,x+2,y+2,fill='#1764ed' if valid else '#a4a9b0',outline='')
            if last and valid and temp_valid(last,s) and r['t']-last['t']<=s['gap_s']:c.create_line(*xy(last),x,y,fill='#1764ed',width=2)
            last=r
        for i in range(5):v=lo+(hi-lo)*i/4;c.create_text(25,h-35-(v-lo)/(hi-lo)*(h-70),text=self.tr(f'{v:.2f}'))
        c.create_text(w-30,h-12,text=self.tr(f'{end:.1f}s'),anchor='e');c.create_text(70,12,text=self.tr(f'{n["node"]} · 环境 {a["conditions"]["environment_c"]}℃ · 灰点为测温质量范围外'),anchor='w')
    def tick(self):
        try:
            self.poll_vehicle()
            for _ in range(1000):
                try:e=self.events.get_nowait()
                except queue.Empty:break
                self.process_event(e)
            now=time.monotonic()
            if self.binding_scan_t is not None:
                bound=set(self.project.data['bindings'].values());found=[e for e,v in self.presence.items() if e not in bound and sum(t>=max(self.binding_scan_t,now-2) for t in v)>=2]
                if len(found)==1:self.epc_var.set(found[0]);self.binding_status.set('已稳定发现1枚未绑定标签，核对后确认')
                elif len(found)>1:self.epc_var.set('');self.binding_status.set('发现多枚新标签，请移开其他未绑定标签，再识别。候选：'+' / '.join(e[-8:] for e in found))
            a=self.active
            if a:
                elapsed=now-a['t0'];s=a['conditions']['settings'];mode=a['conditions']['mode']
                if a['fault']:
                    self.release_vehicle('采集故障，已释放车端')
                    self.end_run(cancel=True,status='INTERRUPTED')
                elif mode=='plane':
                    self.run_status.set(f'#{a["id"]} 采样中 {elapsed:.1f}/{s["sample_s"]:g}s');self.progress['value']=min(100,elapsed/s['sample_s']*100)
                    if elapsed>=s['sample_s']:self.end_run()
                elif mode=='dynamic':self.run_status.set(f'#{a["id"]} 通过计时 {elapsed:.2f}s，目标时长 {s["track_m"]/s["target_speed_mps"]:.2f}s')
                else:
                    metrics=self.current_metrics();confirmed=sum(m.get('cooling_status')=='CONFIRMED' for m in metrics['tags'].values())
                    if a['stage']=='BASELINE':self.cool_status.set(f'基准采集中 {elapsed:.1f}s / 至少{s["baseline_s"]:g}s；新鲜有效基准 {len(self.baseline_values(elapsed))}/{len(a["conditions"]["nodes"])}')
                    elif a['stage']=='SPRAY':self.cool_status.set(f'喷洒已标记 {elapsed-a["spray_t"]:.1f}s；计划{s["spray_s"]:g}s，请现场停止后点击“记录喷洒结束”；已确认降温{confirmed}枚')
                    else:
                        remaining=s['observe_s']-(elapsed-a['spray_end']);self.cool_status.set(f'喷洒后观察，剩余{max(0,remaining):.1f}s；已确认降温{confirmed}/{len(a["conditions"]["nodes"])}')
                        if remaining<=0:self.end_run()
                if self.active and now-getattr(self,'last_paint',0)>.4:
                    if mode=='plane':
                        self.draw_plane_results()
                    elif mode=='cooling':
                        self.draw_temperature()
                    self.last_paint=now
        except Exception as e:
            self.last_error=traceback.format_exc();self.log('运行错误：'+str(e));
            self.release_vehicle('采集故障，已释放车端')
            if self.worker:self.worker.stop_requested.set()
            self.ready=False
            if self.active and self.active['conditions'].get('vehicle'):
                failed=self.active
                self.active=None
                self.refresh_vehicle()
                self.run_status.set('采集写入中断。请保留实验目录并从数据库恢复。')
                try:
                    self.session.finish(failed['id'],time.monotonic()-failed['t0'],'INTERRUPTED',
                                        dict(result='INVALID',reason=str(e),tags={}))
                except (OSError, ValueError, sqlite3.Error):
                    # A failed database may still hold the original RUNNING row.
                    # Session recovery marks it as interrupted on the next open.
                    pass
            elif self.active:
                self.active['fault']='程序错误：'+str(e)
        self.tick_id=self.root.after(50,self.tick)
    def space(self,event):
        if event.widget.winfo_class() in ('TEntry','Entry','Text','TCombobox','TButton','Button','TCheckbutton','Spinbox','TSpinbox'):return
        if self.page_index==5:
            if self.active and self.active['conditions']['mode']=='dynamic':self.end_run()
            elif self.active is None:self.start_dynamic()
            return 'break'
    @guarded
    def close(self):
        if self.active:
            if not messagebox.askyesno(self.tr('试验进行中'),self.tr('取消当前试验并关闭？已采原始数据保留。若正在手动喷洒，请先现场停止。'),parent=self.root):return
            try:
                self.end_run(cancel=True)
            finally:
                self.release_vehicle()
        self.release_vehicle()
        if self.worker:self.worker.stop_requested.set();self.worker.join(timeout=2)
        if self.session:self.export_data();self.session.close();self.session=None
        self.save_current()
        if self.tick_id:self.root.after_cancel(self.tick_id)
        self.root.destroy()


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--demo',action='store_true');parser.add_argument('--data-root');parser.add_argument('--language',choices=list(LANGUAGES));a=parser.parse_args();root=tk.Tk();App(root,a.demo,a.data_root,a.language);root.mainloop()
if __name__=='__main__':main()

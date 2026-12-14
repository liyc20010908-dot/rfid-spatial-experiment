/* Spatial views share the experiment's coordinates and comparison settings. */
const defaultSpatialCamera = {yaw:-.55,pitch:-.27,zoom:1};
const spatialCamera = {...defaultSpatialCamera};
const planeSpacingLimits = {min:50,max:200,step:25};
const spatialState = {
  view:'single', profile:null, configs:[], reference:'', sliceConfig:'',
  layer:'', node:'', metric:'signal', layerSpacing:100, sliceDirection:'zx', sliceMode:'points',
};
const spatialStatuses = {
  UNMEASURED:['○','未测'],UNREAD:['×','未读到'],INSUFFICIENT:['△','样本不足'],
  NO_VALID_TEMP:['◇','无有效温度'],NO_VALID_RSSI:['◇','无有效RSSI'],
  NO_TEMP_STATS:['—','该轮没有测温稳定性统计'],
};
const spatialProfiles = DATA.spatial_profiles;
const comparePlots = new Map();
const bounded = (x,min,max) => Math.max(min,Math.min(max,x));
let sliceVisibilityObserver;
let sliceResizeObserver;

function spatialNode(tag,text,cls){
  const el=document.createElement(tag);
  if(text!==undefined)el.textContent=text;
  if(cls)el.className=cls;
  return el;
}
function antennaSummary(cfg){
  if(!cfg)return t('请选择要用于采样的天线配置');
  const count=cfg.antennas.length;
  const label=count===1?t('启用 1 根天线'):t('启用 {0} 根天线').replace('{0}',count);
  return label+' · '+cfg.antennas.map(a=>'Ant'+a.port).join(' / ');
}
function attachAntennaInfo(host,cfg,queries){
  const key=JSON.stringify([language,cfg?.id,queries]);
  if(host.dataset.key===key)return;
  const opened=host.querySelector('details')?.open||false;
  host.replaceChildren();
  host.dataset.key=key;
  if(!cfg)return;
  const details=spatialNode('details',undefined,'spatial-antenna-list');
  details.open=opened;
  details.dataset.noI18n='';
  details.append(spatialNode('summary',antennaSummary(cfg)));
  const ul=spatialNode('ul');
  ul.append(spatialNode('li',t('原始配置名')+' · '+cfg.name));
  ul.lastChild.dataset.noI18n='';
  for(const a of cfg.antennas){
    const text=t('Ant{0} · X {1} cm · Y {2} cm · 高度 {3} cm · 朝向 {4}° · 俯仰 {5}°')
      .replace(/\{(\d+)\}/g,(_,index)=>[a.port,fmt(a.x_m*100,1),fmt(a.y_m*100,1),fmt(a.z_m*100,1),a.yaw_deg,a.pitch_deg][Number(index)]);
    const query=queries?.[a.port];
    ul.append(spatialNode('li',text+' · '+(query?t('{0} 次查询').replace('{0}',query):t('暂无查询记录'))));
  }
  details.append(ul);
  host.append(details);
}
function renderOriginalAntennaInfo(cfg){
  const entries=Object.entries(DATA.antenna_queries[cfg?.id]||{});
  const used=entries.find(([angle])=>Number(angle)===Number($('angle').value));
  attachAntennaInfo($('singleAntennaInfo'),cfg,used?.[1]);
}

function paintSpatialScene(ctx,w,h,scene){
  const {geometry:g,layers,points,antennas,camera}=scene;
  const sx=Math.max(.18,(g.columns-1)*g.horizontal_m)/2;
  const sz=Math.max(.18,(g.rows-1)*g.vertical_m)/2;
  const x1=g.lateral_m-sx,x2=g.lateral_m+sx;
  const z1=Math.max(0,g.center_height_m-sz),z2=g.center_height_m+sz;
  const yMax=Math.max(.4,...layers.map(l=>l.distance_m));
  const origin={x_m:0,y_m:0,z_m:0};
  const axis=[['X',{...origin,x_m:Math.max(.25,x2+.16)}],['Y',{...origin,y_m:yMax+.12}],
              ['Z',{...origin,z_m:Math.max(.25,z2+.13)}]];
  const outlines=layers.map(l=>[[x1,z1],[x2,z1],[x2,z2],[x1,z2]].map(([x,z])=>({x_m:x,y_m:l.distance_m,z_m:z})));
  const labels=layers.map(l=>({x_m:x2,y_m:l.distance_m,z_m:Math.max(0,z1-.12)}));
  const allAntennas=scene.frameAntennas||antennas;
  const depths=layers.map(layer=>layer.distance_m);
  const pivot={
    x_m:g.lateral_m,
    y_m:depths.length?(Math.min(...depths)+Math.max(...depths))/2:0,
    z_m:g.center_height_m,
  };
  const margin={left:Math.min(52,w*.19),right:Math.min(49,w*.18),top:scene.top??12,bottom:scene.bottom??28};
  const fitWidth=Math.min(w,scene.fitWidth||w);
  const halfWidth=(fitWidth-margin.left-margin.right)/2;
  const availableHeight=h-margin.top-margin.bottom;
  const upper=availableHeight*.44,lower=availableHeight-upper;
  const ox=(w+margin.left-margin.right)/2,oy=margin.top+upper;
  function relative(p,angle){
    const x=p.x_m-pivot.x_m,y=p.y_m-pivot.y_m,z=p.z_m-pivot.z_m;
    const cos=Math.cos(angle.yaw),sin=Math.sin(angle.yaw);
    const depth=x*sin+y*cos;
    return {x:x*cos-y*sin,y:depth*Math.sin(angle.pitch)-z*Math.cos(angle.pitch),depth};
  }
  // Use one scale across rotations. Fit the array in any direction and the
  // reference axes and installed antennas in the default view.
  const lattice=outlines.flat();
  const radius=Math.max(.15,...lattice.map(p=>Math.hypot(p.x_m-pivot.x_m,p.y_m-pivot.y_m,p.z_m-pivot.z_m)));
  const frame=[origin,...axis.map(([,point])=>point),...lattice,...labels,...allAntennas]
    .map(p=>relative(p,defaultSpatialCamera));
  const widthLimit=Math.max(.1,...frame.map(p=>Math.abs(p.x)));
  const topLimit=Math.max(.1,...frame.map(p=>-p.y));
  const bottomLimit=Math.max(.1,...frame.map(p=>p.y));
  const scale=Math.min(halfWidth/radius,upper/radius,halfWidth/widthLimit,upper/topLimit,lower/bottomLimit)*camera.zoom;
  function project(p){
    const q=relative(p,camera);
    return {x:ox+q.x*scale,y:oy+q.y*scale,depth:q.depth};
  }
  const spacing=scene.layerSpacing??1;
  function projectLayer(point){
    return project({...point,y_m:pivot.y_m+(point.y_m-pivot.y_m)*spacing});
  }
  function line(a,b,color,width=1){
    ctx.strokeStyle=color;ctx.lineWidth=width;ctx.beginPath();ctx.moveTo(a.x,a.y);ctx.lineTo(b.x,b.y);ctx.stroke();
  }
  ctx.save();
  ctx.beginPath();ctx.rect(0,Math.max(0,margin.top-10),w,h-Math.max(0,margin.top-10)-(scene.bottom?scene.bottom-16:0));ctx.clip();
  ctx.font='11px sans-serif';
  ctx.fillStyle='#526881';
  const zero=project(origin);
  const extendedY=depths.length?pivot.y_m+(Math.max(...depths)-pivot.y_m)*spacing+.12:0;
  for(const [letter,end] of axis){
    const displayedEnd=letter==='Y'&&spacing>1?{...end,y_m:Math.max(end.y_m,extendedY)}:end;
    const tip=project(displayedEnd);
    line(zero,tip,'#7c90a8');
    ctx.fillText(letter,tip.x+4,tip.y+(letter==='Z'?-3:12));
  }
  ctx.fillStyle='#213a5c';
  ctx.beginPath();ctx.arc(zero.x,zero.y,2.7,0,Math.PI*2);ctx.fill();ctx.fillText('0',zero.x-11,zero.y+13);
  for(let i=0;i<outlines.length;i++){
    const corners=outlines[i].map(projectLayer);
    const color=layers[i].plane===scene.selectedPlane?'#7ba6e8':'#d6e1ee';
    corners.forEach((a,j)=>line(a,corners[(j+1)%4],color));
    const p=projectLayer(labels[i]);ctx.fillStyle='#526881';ctx.fillText(distanceText(layers[i]),p.x,p.y+9);
  }
  const projected=points.map(p=>({p,...projectLayer(p)})).sort((a,b)=>b.depth-a.depth);
  for(const hit of projected)scene.paint(hit.p,hit.x,hit.y);
  for(const a of antennas){
    const rad=Math.PI/180,yaw=a.yaw_deg*rad,pitch=a.pitch_deg*rad;
    const horizontal=[Math.cos(yaw),-Math.sin(yaw),0];
    const vertical=[-Math.sin(yaw)*Math.sin(pitch),-Math.cos(yaw)*Math.sin(pitch),Math.cos(pitch)];
    const add=(x,z)=>project({
      x_m:a.x_m+x*horizontal[0]+z*vertical[0],
      y_m:a.y_m+x*horizontal[1]+z*vertical[1],
      z_m:a.z_m+z*vertical[2],
    });
    const center=project(a);
    const corners=[add(-.065,-.09),add(.065,-.09),add(.065,.09),add(-.065,.09)];
    ctx.fillStyle='#7650b7';ctx.beginPath();
    corners.forEach((q,j)=>j?ctx.lineTo(q.x,q.y):ctx.moveTo(q.x,q.y));ctx.closePath();ctx.fill();
    const tip=project({x_m:a.x_m+.27*Math.cos(pitch)*Math.sin(yaw),
       y_m:a.y_m+.27*Math.cos(pitch)*Math.cos(yaw),z_m:a.z_m+.27*Math.sin(pitch)});
    line(center,tip,'#7650b7',1.6);
    const angle=Math.atan2(tip.y-center.y,tip.x-center.x);
    for(const offset of [-.5,.5])line(tip,{x:tip.x-7*Math.cos(angle+offset),y:tip.y-7*Math.sin(angle+offset)},'#7650b7',1.5);
    ctx.fillStyle='#653999';
    ctx.fillText('Ant'+a.port,center.x-30,center.y-10);
  }
  const selected=projected.find(hit=>hit.p.key===scene.selectedKey&&scene.selectedKey);
  if(selected){
    ctx.strokeStyle='#164fbd';ctx.lineWidth=1.7;ctx.beginPath();
    ctx.arc(selected.x,selected.y,7,0,Math.PI*2);ctx.stroke();
    ctx.fillStyle='#164fbd';ctx.fillText(selected.p.node,selected.x+9,selected.y-5);
  }
  if(scene.showPivot){
    const center=project(pivot);
    ctx.beginPath();
    ctx.moveTo(center.x-8,center.y);ctx.lineTo(center.x+8,center.y);
    ctx.moveTo(center.x,center.y-8);ctx.lineTo(center.x,center.y+8);
    ctx.strokeStyle='white';ctx.lineWidth=4.5;ctx.stroke();
    ctx.strokeStyle='#087586';ctx.lineWidth=2;ctx.stroke();
  }
  ctx.restore();
  return projected;
}

function distanceText(layer){return Number((layer.distance_m*100).toFixed(3))+' cm'}
function profile(){return spatialState.profile}
function selectedLayer(){return profile().layers.find(l=>l.id===spatialState.layer)}
function pointKey(){return spatialState.layer+':'+spatialState.node}
function cellFor(id,key){return profile().cells[id]?.[key]}
function setSpatialProfile(prof){
  spatialState.profile=prof;
  if(!prof)return;
  if(!prof.layers.some(l=>l.id===spatialState.layer))spatialState.layer=prof.layers[0].id;
  if(!prof.nodes.some(n=>n.node===spatialState.node))spatialState.node=prof.nodes[0].node;
}
function setCompareSelection(configIds){
  spatialState.configs=configIds;
  if(!configIds.includes(spatialState.reference))spatialState.reference=configIds[0]||'';
}
function metricCell(cell,metric){
  if(!cell)return {status:'UNMEASURED',value:null};
  return metric==='signal'?{status:cell.signal_status,value:cell.rssi}:{status:cell.temp_status,value:cell.temp_gap};
}
function metricText(metric){return t(metric==='signal'?'RSSI均值':'最长无有效温度')}
function spatialMeasurement(cell,metric){
  const {status,value}=metricCell(cell,metric);
  const measure=value===null?'—':fmt(value,2)+(metric==='temp'?' s':'');
  if(status==='MEASURED')return measure;
  return t(spatialStatuses[status]?.[1]||status)+(value===null?'':' · '+measure);
}
function metricColor(metric,value,pale=false){
  if(metric==='signal'){
    const colors=pale?['#e1ebfb','#b9d5fa','#82afea']:['#94b4e6','#518cd7','#1c59b7'];
    return colors[value<10?0:value<18?1:2];
  }
  const limit=profile().settings.temperature_gap_s??S.temperature_gap_s;
  const colors=pale?['#d8f2e7','#fff0d3','#ffcdc0']:['#23966f','#cb841d','#d45138'];
  return colors[value<=limit/2?0:value<=limit?1:2];
}
function paintMetric(ctx,point,x,y,metric){
  const {status,value}=metricCell(point.cell,metric);
  if(status==='MEASURED'){
    ctx.fillStyle=metricColor(metric,value);ctx.beginPath();ctx.arc(x,y,3.8,0,Math.PI*2);ctx.fill();
  }else{
    ctx.fillStyle=status==='INSUFFICIENT'?'#a96a22':'#71829b';
    ctx.fillText(spatialStatuses[status]?.[0]||'○',x-4,y+4);
  }
}
function spatialLegend(element,metrics,antennas=false){
  element.replaceChildren();
  const limit=profile().settings.temperature_gap_s??S.temperature_gap_s;
  const bands={
    signal:[['< 10',5],['10–<18',12],['≥ 18',20]],
    temp:[['≤ '+fmt(limit/2,2)+' s',limit/2],[fmt(limit/2,2)+'–'+fmt(limit,2)+' s',limit],['> '+fmt(limit,2)+' s',limit+1]],
  };
  for(const key of metrics){
    element.append(spatialNode('strong',metricText(key)));
    for(const [label,val] of bands[key]){
      const item=spatialNode('span'),mark=spatialNode('i');
      mark.style.backgroundColor=metricColor(key,val);
      item.append(mark,label);element.append(item);
    }
  }
  if(antennas){
    const item=spatialNode('span'),mark=spatialNode('i');
    mark.style.backgroundColor='#7650b7';mark.style.borderRadius='2px';
    item.append(mark,t('启用天线及朝向'));element.append(item);
  }
  appendSpatialStatuses(element,metrics);
}
function appendSpatialStatuses(element,metrics){
  for(const status of ['UNMEASURED','UNREAD','INSUFFICIENT','NO_VALID_TEMP','NO_VALID_RSSI']){
    if((status==='NO_VALID_TEMP'&&!metrics.includes('temp'))||(status==='NO_VALID_RSSI'&&!metrics.includes('signal')))continue;
    const [icon,label]=spatialStatuses[status];
    element.append(spatialNode('span',icon+' '+t(label)));
  }
  if(metrics.includes('temp')&&profile().settings.temperature_gap_s==null)
    element.append(spatialNode('span','— '+t(spatialStatuses.NO_TEMP_STATS[1])));
}

function selectSpatialPoint(layer,node){
  spatialState.layer=layer;spatialState.node=node;
  $('comparePlane').value=layer;
  $('compareNode').value=node;
  if(spatialState.view==='slices')refreshSliceSelection();
  else drawCompareScenes();
}
function refreshSliceSelection(){
  const cell=cellFor(spatialState.sliceConfig,pointKey()),layer=selectedLayer();
  let text=distanceText(layer)+' · '+spatialState.node+'  |  '+metricText('signal')+' '+spatialMeasurement(cell,'signal')
    +'  |  '+metricText('temp')+' '+spatialMeasurement(cell,'temp');
  if(cell?.temp_p95!=null){
    text+='  |  P95 '+fmt(cell.temp_p95,2)+' s · '+t('温度超时次数')+' '+cell.temp_timeouts
      +' · '+t('测温通过轮次')+' '+cell.temp_passes+'/'+cell.tested;
  }
  $('sliceSelection').textContent=text;
  for(const button of $('sliceWall').querySelectorAll('button'))
    button.setAttribute('aria-pressed',String(button.dataset.point===pointKey()));
}

function sliceCoordinates(values){
  return [...new Set(values)].sort((a,b)=>a-b);
}
function sliceGroups(p){
  const points=(layer,nodes,coordinate)=>nodes.map(node=>({
    node,layer,u:coordinate(node),z:node.z_m,cell:cellFor(spatialState.sliceConfig,layer.id+':'+node.node),
  }));
  if(spatialState.sliceDirection==='zx'){
    return p.layers.map(layer=>({
      title:'Y = '+distanceText(layer)+' · '+t('平面')+' '+layer.plane+(layer.planned?' · '+t('计划值'):''),
      points:points(layer,p.nodes,node=>node.x_m),
    }));
  }
  const columns=new Map();
  for(const node of p.nodes){
    if(!columns.has(node.x_m))columns.set(node.x_m,[]);
    columns.get(node.x_m).push(node);
  }
  return [...columns].sort(([a],[b])=>a-b).map(([x,nodes])=>{
    const labels=new Set(nodes.map(node=>node.node.match(/^([A-Za-z]+)\d+$/)?.[1]));
    const column=labels.size===1?[...labels][0]:null;
    const cm=Number((x*100).toFixed(3));
    return {
      title:'X = '+(cm>0?'+':'')+cm+' cm'+(column?' · '+t('{0} 列').replace('{0}',column):''),
      points:p.layers.flatMap(layer=>points(layer,nodes,()=>layer.distance_m)),
    };
  });
}
function makeSliceButton(point,metric,plot=false){
  const {node,layer,cell}=point;
  const {status,value}=metricCell(cell,metric);
  const label=status==='MEASURED'?(plot?'●':node.node):spatialStatuses[status]?.[0]||'○';
  const button=spatialNode('button',label,plot?'spatial-map-point':'spatial-cell');
  button.type='button';button.dataset.point=layer.id+':'+node.node;button.dataset.state=status;
  button.title=node.node+' · '+spatialMeasurement(cell,metric);
  button.setAttribute('aria-label',t('平面')+' '+layer.plane+' · '+distanceText(layer)+' · '+metricText(metric)+' · '+button.title);
  button.setAttribute('aria-pressed',String(button.dataset.point===pointKey()));
  if(status==='MEASURED'&&(!plot||spatialState.sliceMode!=='heat')){
    const color=metricColor(metric,value,!plot);
    if(plot)button.style.color=color;
    else button.style.backgroundColor=color;
  }
  button.onclick=()=>selectSpatialPoint(layer.id,node.node);
  return button;
}
function slicePalette(metric,p){
  if(metric==='signal')return [[0,'#5077af'],[8,'#aec7e1'],[16,'#f5e8c3'],[24,'#efad80'],[31,'#bd604e']];
  const limit=p.settings.temperature_gap_s??S.temperature_gap_s??2;
  const max=Math.max(p.settings.sample_s??10,2*limit);
  return [[0,'#8dc6de'],[limit/2,'#a9dbca'],[limit,'#f9e9a9'],[limit+(max-limit)*.375,'#efa573'],[max,'#bd604e']];
}
function sliceLegend(p,heat){
  const host=$('sliceOverviewLegend'),metrics=['signal','temp'];
  if(!heat){spatialLegend(host,metrics);return;}
  host.replaceChildren();
  for(const metric of metrics){
    const scale=slicePalette(metric,p),maximum=scale.at(-1)[0];
    const item=spatialNode('div',undefined,'spatial-gradient-legend');
    const title=spatialNode('div');
    title.append(spatialNode('strong',metricText(metric)),spatialNode('small',t(metric==='signal'?'OnChipRSSI 原始码':'秒 · 越短越好')));
    const bar=spatialNode('div',undefined,'spatial-gradient-bar');
    bar.style.background='linear-gradient(to right,'+scale.map(([value,color])=>color+' '+(100*value/maximum)+'%').join(',')+')';
    const ticks=spatialNode('div',undefined,'spatial-gradient-ticks');
    for(const [i,[value]] of scale.entries()){
      const tick=spatialNode('span',(metric==='temp'&&i===scale.length-1?'≥':'')+Number(value.toFixed(2)));
      tick.style.left=(100*value/maximum)+'%';
      ticks.append(tick);
    }
    item.append(title,bar,ticks);host.append(item);
  }
  host.append(spatialNode('span','● '+t('采样充分')));
  appendSpatialStatuses(host,metrics);
  host.append(spatialNode('span','· '+t('底色为插值估计')));
}

function sliceHeatField(points,metric,p){
  const samples=points.map(point=>({...point,...metricCell(point.cell,metric)}))
    .filter(point=>point.status==='MEASURED'&&Number.isFinite(point.value));
  if(samples.length<3)return null;
  const first=samples[0],second=samples.find(point=>point.u!==first.u||point.z!==first.z);
  if(!second||!samples.some(point=>Math.abs((second.u-first.u)*(point.z-first.z)
     -(second.z-first.z)*(point.u-first.u))>1e-10))return null;
  // Fill the tested slice in continuous space. Retain measured/missing
  // symbols separately, and never extend the estimate to untested end planes.
  const tested=points.filter(point=>point.cell);
  const u0=Math.min(...tested.map(point=>point.u)),u1=Math.max(...tested.map(point=>point.u));
  const z0=Math.min(...tested.map(point=>point.z)),z1=Math.max(...tested.map(point=>point.z));
  const raster=document.createElement('canvas');raster.width=96;raster.height=96;
  const context=raster.getContext('2d'),pixels=context.createImageData(raster.width,raster.height);
  const palette=slicePalette(metric,p).map(([value,color])=>[value,[1,3,5].map(i=>parseInt(color.slice(i,i+2),16))]);
  for(let r=0;r<raster.height;r++){
    const z=z1-(z1-z0)*r/(raster.height-1);
    for(let c=0;c<raster.width;c++){
      const u=u0+(u1-u0)*c/(raster.width-1);
      let total=0,weights=0;
      for(const point of samples){
        const weight=1/Math.max(1e-12,(u-point.u)**2+(z-point.z)**2);
        total+=point.value*weight;weights+=weight;
      }
      const value=total/weights;
      const next=palette.findIndex(([stop])=>stop>=value);
      const high=next<0?palette.length-1:Math.max(1,next);
      const [lo,a]=palette[high-1],[hi,b]=palette[high];
      const mix=bounded((value-lo)/(hi-lo),0,1),index=(r*raster.width+c)*4;
      for(let k=0;k<3;k++)pixels.data[index+k]=a[k]+(b[k]-a[k])*mix;
      pixels.data[index+3]=255;
    }
  }
  context.putImageData(pixels,0,0);
  return {raster,u0,u1,z0,z1};
}
function sliceTicks(values,count){
  if(values.length<=count)return values;
  return Array.from({length:count},(_,i)=>values[Math.round(i*(values.length-1)/(count-1))]);
}
function drawSliceMap(map,axes,field,marks,side){
  const width=map.clientWidth,height=map.clientHeight;
  if(!width||!height)return;
  const ratio=Math.min(window.devicePixelRatio||1,2),canvas=map.firstElementChild;
  canvas.width=width*ratio;canvas.height=height*ratio;
  const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);
  const left=43,right=width-11,top=12,bottom=height-35;
  const mapping=(values,a,b)=>values[0]===values.at(-1)?()=>((a+b)/2):
    value=>a+(b-a)*(value-values[0])/(values.at(-1)-values[0]);
  const toX=mapping(axes.u,left,right),toY=mapping(axes.z,bottom,top);
  if(field)ctx.drawImage(field.raster,toX(field.u0),toY(field.z1),toX(field.u1)-toX(field.u0),toY(field.z0)-toY(field.z1));
  ctx.font='11px sans-serif';ctx.fillStyle='#526881';ctx.strokeStyle=field?'#ffffffb5':'#e3e9f2';ctx.lineWidth=.8;
  ctx.textBaseline='middle';
  for(const value of sliceTicks(axes.z,6)){
    const y=toY(value);
    ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(right,y);ctx.stroke();
    ctx.textAlign='right';ctx.fillText(Number((value*100).toFixed(2)),left-4,y);
  }
  for(const value of sliceTicks(axes.u,Math.max(2,Math.min(5,Math.floor((right-left)/40))))){
    const x=toX(value);
    ctx.beginPath();ctx.moveTo(x,top);ctx.lineTo(x,bottom);ctx.stroke();
    ctx.textAlign=x===left?'left':x===right?'right':'center';
    ctx.fillText(Number((value*100).toFixed(2)),x,bottom+12);
  }
  ctx.strokeStyle='#acbcd0';ctx.strokeRect(left,top,right-left,bottom-top);
  ctx.textAlign='center';
  ctx.fillText(t(side?'Y 距离（cm）':'X 横向（cm）'),(left+right)/2,height-6);
  ctx.save();ctx.translate(8,(top+bottom)/2);ctx.rotate(-Math.PI/2);ctx.fillText(t('Z 高度（cm）'),0,0);ctx.restore();
  for(const {button,point,offset} of marks){
    button.style.left=(toX(point.u)+offset)+'px';button.style.top=toY(point.z)+'px';
  }
}

function renderSliceWall(){
  const wall=$('sliceWall'),p=profile();
  const side=spatialState.sliceDirection==='zy',heat=spatialState.sliceMode==='heat';
  for(const [attribute,key,label] of [['slice-direction','sliceDirection','截面方向'],['slice-mode','sliceMode','显示方式']]){
    $(attribute==='slice-direction'?'sliceDirections':'sliceModes').setAttribute('aria-label',t(label));
    for(const button of document.querySelectorAll('[data-'+attribute+']'))
      button.setAttribute('aria-pressed',String(button.getAttribute('data-'+attribute)===spatialState[key]));
  }
  $('sliceDirectionNote').textContent=t(side?'固定 X，横轴为距天线平面 Y，纵轴为离地高度 Z。':'从天线侧看，横向为 X，高度为 Z。')
    +(heat?' '+t('连续色温图只使用采样充分的测点。'):'');
  sliceVisibilityObserver?.disconnect();sliceResizeObserver?.disconnect();
  wall.replaceChildren();
  sliceLegend(p,heat);
  const axes={
    u:sliceCoordinates(side?p.layers.map(l=>l.distance_m):p.nodes.map(n=>n.x_m)),
    z:sliceCoordinates(p.nodes.map(n=>n.z_m)),
  };
  const drawJobs=new WeakMap();
  sliceResizeObserver=new ResizeObserver(entries=>{
    for(const {target} of entries)if(target.isConnected)drawJobs.get(target)?.();
  });
  const resize=sliceResizeObserver;
  const visible=new IntersectionObserver(entries=>{
    for(const entry of entries){
      if(entry.isIntersecting&&entry.target.isConnected){
        drawJobs.get(entry.target)?.();
        resize.observe(entry.target);visible.unobserve(entry.target);
      }
    }
  },{rootMargin:'180px'});
  sliceVisibilityObserver=visible;
  for(const group of sliceGroups(p)){
    const card=spatialNode('section',undefined,'spatial-slice-card');
    const heading=spatialNode('header',undefined,'spatial-slice-heading');
    const tested=group.points.some(point=>point.cell);
    const count=group.points.filter(point=>point.cell?.joint_pass).length;
    heading.append(spatialNode('h3',group.title),
      spatialNode('p',tested?t('RSSI 和测温均达标')+' '+count+'/'+group.points.length:t('未测'),'muted'));
    card.append(heading);
    const pair=spatialNode('div',undefined,'spatial-pair');
    for(const metric of ['signal','temp']){
      const figure=spatialNode('figure');
      figure.append(spatialNode('figcaption',metricText(metric)));
      if(!side&&!heat){
        const grid=spatialNode('div',undefined,'spatial-grid');
        grid.style.gridTemplateColumns='repeat('+p.geometry.columns+',minmax(25px,1fr))';
        grid.style.gridTemplateRows='repeat('+p.geometry.rows+',minmax(27px,auto))';
        for(const point of group.points){
          const button=makeSliceButton(point,metric);
          button.style.gridColumn=String(point.node.column+1);button.style.gridRow=String(point.node.row+1);
          grid.append(button);
        }
        figure.append(grid);
      }else{
        const map=spatialNode('div',undefined,'spatial-slice-map');
        const canvas=spatialNode('canvas');canvas.setAttribute('aria-hidden','true');map.append(canvas);figure.append(map);
        let field,marks;
        drawJobs.set(map,()=>{
          if(!marks){
            field=heat?sliceHeatField(group.points,metric,p):null;
            if(heat&&!field)figure.append(spatialNode('small',t('有效点不足，未生成色温图。'),'muted spatial-heat-empty'));
            const positions=new Map();
            for(const point of group.points){
              const key=point.u+':'+point.z;
              if(!positions.has(key))positions.set(key,[]);
              positions.get(key).push(point);
            }
            marks=[...positions.values()].flatMap(points=>points.map((point,i)=>{
              const button=makeSliceButton(point,metric,true);map.append(button);
              return {button,point,offset:(i-(points.length-1)/2)*10};
            }));
          }
          drawSliceMap(map,axes,field,marks,side);
        });
        visible.observe(map);
      }
      pair.append(figure);
    }
    card.append(pair);wall.append(card);
  }
  refreshSliceSelection();
}

function renderCompareChoices(){
  const host=$('compareConfigList'),legend=$('compareConfigCount');
  const previous=document.activeElement?.dataset.compareConfig;
  host.replaceChildren(legend);
  legend.textContent=t('已选 {0} 套配置').replace('{0}',spatialState.configs.length);
  for(const cfg of configs){
    const label=spatialNode('label'),input=spatialNode('input');
    input.type='checkbox';input.value=cfg.id;input.checked=spatialState.configs.includes(cfg.id);
    input.dataset.compareConfig=cfg.id;
    input.onchange=()=>{
      setCompareSelection(Array.from(host.querySelectorAll('input:checked'),element=>element.value));
      renderCompare();
    };
    label.append(input,reportConfigLabel(cfg.id));
    host.append(label);
    if(previous===cfg.id)input.focus({preventScroll:true});
  }
  options($('compareReference'),spatialState.configs.map(id=>[id,reportConfigLabel(id)]));
  $('compareReference').disabled=spatialState.configs.length<2;
  $('compareReference').value=spatialState.reference;
}
function prepareComparePlot(configId,index){
  const wrap=spatialNode('section',undefined,'spatial-scene');
  const box=spatialNode('div',undefined,'spatial-plot-box'),title=spatialNode('h3'),antennaInfo=spatialNode('div');
  const plot=spatialNode('canvas'),caption=spatialNode('div',undefined,'spatial-point-info');
  const position=spatialNode('span'),value=spatialNode('strong');
  caption.id='spatialPointCaption'+index;
  plot.setAttribute('aria-describedby',caption.id);
  plot.setAttribute('role','img');
  caption.append(position,value);box.append(title,antennaInfo,plot);
  wrap.append(box,caption);
  const panel={wrap,plot,title,antennaInfo,position,value,hits:[]};
  connectCompareCamera(panel);
  comparePlots.set(configId,panel);
  return panel;
}
function renderCompare(){
  renderCompareChoices();
  $('compareEmpty').hidden=!!spatialState.configs.length;
  const grid=$('compareScenes');
  const changed=JSON.stringify(Array.from(comparePlots.keys()))!==JSON.stringify(spatialState.configs);
  if(changed){
    grid.replaceChildren();
    comparePlots.clear();
    spatialState.configs.forEach((id,index)=>grid.append(prepareComparePlot(id,index).wrap));
  }
  grid.dataset.count=String(spatialState.configs.length);
  grid.classList.toggle('five-or-more',spatialState.configs.length>=5);
  for(const [id,panel] of comparePlots){
    const cfg=reportConfig(id);
    panel.title.textContent=reportConfigLabel(id);
    panel.plot.setAttribute('aria-label',reportConfigLabel(id)+' · '+metricText(spatialState.metric));
    attachAntennaInfo(panel.antennaInfo,cfg,profile().antenna_queries[id]);
  }
  spatialLegend($('compareLegend'),[spatialState.metric],true);
  drawCompareScenes();
}
function drawCompareScenes(){
  const p=profile();
  if(!p||!comparePlots.size||$('spatialCompare').hidden||!$('spaceSection').classList.contains('active'))return;
  const key=pointKey(),metric=spatialState.metric,reference=metricCell(cellFor(spatialState.reference,key),metric);
  const frameAntennas=spatialState.configs.flatMap(id=>reportConfig(id).antennas);
  const widths=Array.from(comparePlots.values(),panel=>panel.plot.getBoundingClientRect().width||270);
  const fitWidth=Math.min(...widths);
  const ratio=window.devicePixelRatio||1;
  for(const [id,panel] of comparePlots){
    const plot=panel.plot,w=plot.getBoundingClientRect().width||270,h=230;
    plot.width=Math.round(w*ratio);plot.height=Math.round(h*ratio);
    const ctx=plot.getContext('2d');
    ctx.scale(ratio,ratio);ctx.fillStyle='white';ctx.fillRect(0,0,w,h);
    const points=p.layers.flatMap(layer=>p.nodes.map(n=>{
      const key=layer.id+':'+n.node;
      return {...n,key,layer:layer.id,y_m:layer.distance_m,cell:cellFor(id,key)};
    }));
    panel.hits=paintSpatialScene(ctx,w,h,{geometry:p.geometry,layers:p.layers,points,
      antennas:reportConfig(id).antennas,frameAntennas,camera:spatialCamera,fitWidth,selectedKey:key,
      layerSpacing:spatialState.layerSpacing/100,showPivot:$('rotationPivotMarker').checked,
      paint:(point,x,y)=>paintMetric(ctx,point,x,y,metric)});
    const cell=cellFor(id,key),reading=metricCell(cell,metric);
    let delta='';
    if(id===spatialState.reference&&comparePlots.size>1)delta=' · '+t('基准');
    else if(reading.status==='MEASURED'&&reference.status==='MEASURED'){
      const d=reading.value-reference.value;
      delta=' · Δ '+(d>0?'+':'')+fmt(d,2)+(metric==='temp'?' s':'');
    }
    panel.position.textContent=distanceText(selectedLayer())+' · '+spatialState.node;
    panel.value.textContent=(reading.value===null?'':metricText(metric)+' ')+spatialMeasurement(cell,metric)+delta;
  }
}
let spatialFrame=0;
function queueSpatialDraw(){
  if(!spatialFrame)spatialFrame=requestAnimationFrame(()=>{spatialFrame=0;drawCompareScenes();});
}
function connectCompareCamera(panel){
  const plot=panel.plot;
  let drag=null;
  plot.addEventListener('pointerdown',e=>{
    if(e.button!==0)return;
    drag={x:e.clientX,y:e.clientY,moved:false};
    plot.setPointerCapture(e.pointerId);
  });
  plot.addEventListener('pointermove',e=>{
    if(!drag)return;
    const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
    if(!drag.moved&&Math.hypot(dx,dy)<4)return;
    drag={x:e.clientX,y:e.clientY,moved:true};
    plot.classList.add('dragging');
    spatialCamera.yaw+=dx*.008;
    spatialCamera.pitch=bounded(spatialCamera.pitch+dy*.006,-.65,.65);
    queueSpatialDraw();
  });
  function finish(e){
    if(drag&&!drag.moved&&e.type==='pointerup'){
      const r=plot.getBoundingClientRect();
      let picked,limit=13;
      for(const hit of panel.hits){
        const d=Math.hypot(hit.x-e.clientX+r.left,hit.y-e.clientY+r.top);
        if(d<limit){picked=hit.p;limit=d;}
      }
      if(picked)selectSpatialPoint(picked.layer,picked.node);
    }
    drag=null;plot.classList.remove('dragging');
  }
  plot.addEventListener('pointerup',finish);
  plot.addEventListener('pointercancel',finish);
}
function refreshLayerSpacingControls(){
  const group=$('layerSpacingControls');
  const percent=spatialState.layerSpacing;
  $('layerSpacingPercent').textContent=percent+'%';
  group.setAttribute('aria-label',t('层距'));
  for(const button of group.querySelectorAll('[data-layer-spacing]')){
    const action=button.dataset.layerSpacing;
    const label={out:'缩小显示层距',reset:'恢复 100% 层距',in:'增大显示层距'}[action];
    button.setAttribute('aria-label',t(label));
    button.title=t(label);
    button.disabled=(action==='out'&&percent<=planeSpacingLimits.min)||(action==='in'&&percent>=planeSpacingLimits.max);
  }
}
function refreshSpatialView(){
  const view=spatialState.view,p=profile();
  $('singleSpace').hidden=view!=='single';
  $('newSpatial').hidden=view==='single';
  $('sliceOverview').hidden=view!=='slices';
  $('spatialCompare').hidden=view!=='compare';
  $('rotationPivotControl').hidden=view==='slices';
  for(const b of document.querySelectorAll('[data-spatial-view]'))
    b.setAttribute('aria-pressed',String(view===b.dataset.spatialView));
  if(view==='single'){draw();return;}
  $('spatialEmpty').hidden=!!p;
  $('spatialContents').hidden=!p;
  $('spatialProfileLabel').hidden=spatialProfiles.length<2;
  $('spatialCondition').textContent=p?t('标签角度')+' '+p.angle+'° · '+t(p.rotation_axis)+' · '+p.settings.sample_s+' s · '+t('每条件重复次数')+' '+p.settings.repeats:'';
  if(!p)return;
  options($('spatialProfile'),spatialProfiles.map(item=>[item.id,
    t('条件')+' '+item.id+' · '+item.angle+'° · '+item.settings.sample_s+' s']));
  $('spatialProfile').value=p.id;
  if(view==='slices'){
    options($('sliceConfig'),configs.map(c=>[c.id,reportConfigLabel(c.id)]));
    $('sliceConfig').value=spatialState.sliceConfig;
    renderSliceWall();
  }else{
    options($('comparePlane'),p.layers.map(l=>[l.id,t('平面')+' '+l.plane+' · '+distanceText(l)]));
    options($('compareNode'),p.nodes.map(n=>[n.node,n.node]));
    $('comparePlane').value=spatialState.layer;$('compareNode').value=spatialState.node;
    $('compareMetric').value=spatialState.metric;
    for(const control of document.querySelectorAll('[data-camera]')){
      const label={left:'向左旋转',right:'向右旋转',out:'缩小',in:'放大'}[control.dataset.camera];
      control.setAttribute('aria-label',t(label));
    }
    refreshLayerSpacingControls();
    renderCompare();
  }
}
function initializeSpatialReport(){
  // A downloaded report can already contain plots in its saved DOM.
  $('compareScenes').replaceChildren();
  $('sliceWall').replaceChildren();
  setSpatialProfile(spatialProfiles[0]||null);
  const measured=Object.keys(profile()?.cells||{});
  setCompareSelection(configs.filter(c=>measured.includes(c.id)).slice(0,5).map(c=>c.id));
  spatialState.sliceConfig=spatialState.configs[0]||configs[0]?.id||'';
  for(const button of document.querySelectorAll('[data-spatial-view]')){
    button.onclick=()=>{
      spatialState.view=button.dataset.spatialView;
      refreshSpatialView();
    };
  }
  $('spatialProfile').onchange=e=>{setSpatialProfile(spatialProfiles.find(p=>p.id===e.target.value));refreshSpatialView();};
  $('sliceConfig').onchange=e=>{spatialState.sliceConfig=e.target.value;renderSliceWall();};
  for(const [selector,key,attribute] of [['[data-slice-direction]','sliceDirection','sliceDirection'],['[data-slice-mode]','sliceMode','sliceMode']]){
    for(const button of document.querySelectorAll(selector))button.onclick=()=>{
      spatialState[key]=button.dataset[attribute];renderSliceWall();
    };
  }
  $('compareMetric').onchange=e=>{spatialState.metric=e.target.value;renderCompare();};
  $('compareReference').onchange=e=>{spatialState.reference=e.target.value;drawCompareScenes();};
  $('comparePlane').onchange=e=>selectSpatialPoint(e.target.value,spatialState.node);
  $('compareNode').onchange=e=>selectSpatialPoint(spatialState.layer,e.target.value);
  $('rotationPivotMarker').onchange=()=>{
    if(spatialState.view==='single')draw();
    else if(spatialState.view==='compare')drawCompareScenes();
  };
  for(const button of document.querySelectorAll('[data-layer-spacing]')){
    button.onclick=()=>{
      const action=button.dataset.layerSpacing;
      const amount=action==='in'?planeSpacingLimits.step:-planeSpacingLimits.step;
      spatialState.layerSpacing=action==='reset'?100:bounded(spatialState.layerSpacing+amount,planeSpacingLimits.min,planeSpacingLimits.max);
      refreshLayerSpacingControls();
      drawCompareScenes();
    };
  }
  for(const button of document.querySelectorAll('[data-camera]')){
    button.onclick=()=>{
      const action=button.dataset.camera;
      if(action==='left'||action==='right')spatialCamera.yaw+=action==='left'?-.22:.22;
      else spatialCamera.zoom=bounded(spatialCamera.zoom*(action==='in'?1.1:1/1.1),.75,1.28);
      drawCompareScenes();
    };
  }
  refreshSpatialView();
}

function drawVehicleSpeed(run) {
  const panel = $('vehicleSpeedPanel');
  const vehicle = run?.conditions.vehicle;
  panel.hidden = !vehicle;
  if (!vehicle) return;

  const rows = DATA.vehicle_speeds[run.id] || [];
  const duration = run.end_s ?? rows.at(-1)?.t ?? 0;
  const {x, w, h} = canvas('vehicleSpeed');
  x.font = '12px sans-serif';
  x.fillStyle = '#26364d';
  if (duration <= 0 || rows.length === 0) {
    x.fillText(t('暂无车辆速度数据'), 20, 30);
    return;
  }
  const target = run.conditions.settings.target_speed_mps;
  const maximum = rows.reduce((limit, row) => Math.max(limit, row.speed_mps), target) * 1.1;
  const px = seconds => 48 + (w - 76) * seconds / duration;
  const py = speed => h - 30 - (h - 65) * speed / maximum;

  x.strokeStyle = '#9aa9ba';
  x.beginPath();
  x.moveTo(px(0), 30); x.lineTo(px(0), py(0)); x.lineTo(px(duration), py(0));
  x.stroke();
  for (let i = 0; i <= 4; i++) {
    x.fillText((i * duration / 4).toFixed(1) + 's', px(i * duration / 4) - 12, h - 10);
    x.fillText((i * maximum / 4).toFixed(2), 6, py(i * maximum / 4) + 4);
  }

  x.strokeStyle = '#d97706';
  x.setLineDash([5, 4]);
  x.beginPath();
  x.moveTo(px(0), py(target)); x.lineTo(px(duration), py(target));
  x.stroke();
  x.setLineDash([]);

  x.strokeStyle = '#2563eb';
  x.lineWidth = 2;
  x.beginPath();
  rows.forEach((row, i) => {
    const start = Math.max(0, row.t);
    const end = Math.min(duration, rows[i + 1]?.t ?? duration, row.t + vehicle.criteria.max_age_s);
    if (end <= start) return;
    x.moveTo(px(start), py(row.speed_mps));
    x.lineTo(px(end), py(row.speed_mps));
  });
  x.stroke();
  x.fillText(t('车速（m/s） · 蓝色为反馈，橙色为目标'), 12, 18);
}

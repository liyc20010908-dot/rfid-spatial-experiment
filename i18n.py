"""Presentation-only translations. Experiment values and storage keys stay canonical."""
import json,re
from functools import lru_cache
from pathlib import Path
import tkinter as tk

LANGUAGES={'zh':'中文','en':'English','ja':'日本語'}
CATALOG=json.loads(Path(__file__).with_name('translations.json').read_text(encoding='utf-8'))
ENUM_ZH={'plane':'平面','cooling':'喷洒','dynamic':'动态','PASS':'通过','FAIL':'不通过','INVALID':'速度无效','COMPLETE':'已完成','CANCELLED':'已取消','INTERRUPTED':'已中断','RUNNING':'进行中','RECORDED':'已记录','NO_SPRAY':'未喷洒','INSUFFICIENT':'样本不足','UNREAD':'未读到','UNMEASURED':'未测','MEASURED':'有效实测','NO_BASELINE':'无有效基准','CONFIRMED':'已确认降温','NOT_CONFIRMED':'未确认降温','PROVISIONAL':'暂定候选','VERIFIED_IN_REGISTERED_CONFIGURATIONS':'已登记配置内已验证','TESTED_ONLY':'仅限已测条件','NO_CONFIRMED_PASS':'尚无充分验证的通过条件'}

ENUM_ZH.update(CURRENT='温度更新正常',WAITING='等待有效温度',TEMP_VALUE_MISSING='标签可读，温度无效',
               TEMP_TAG_MISSING='近期未读到标签',NO_VALID_TEMP='无有效温度')

def _pattern(text):
    parts=re.split(r'(\{\d+\})',text)
    return re.compile('^'+''.join('(.*?)' if re.fullmatch(r'\{\d+\}',s) else re.escape(s) for s in parts)+'$',re.S)

_PATTERNS=[(key,_pattern(key)) for key in CATALOG if re.search(r'\{\d+\}',key)]
_PREFIXES=[k for k in CATALOG if k.endswith(('：',':',' ')) and len(k.strip())>=3]

def _translate(text,lang,depth=0):
    if depth>4:return text
    if text in ENUM_ZH and lang=='zh':return ENUM_ZH[text]
    pair=CATALOG.get(text)
    if pair is not None:return text if lang=='zh' else pair[0 if lang=='en' else 1]
    for key,pattern in _PATTERNS:
        match=pattern.fullmatch(text)
        if match:
            template=key if lang=='zh' else CATALOG[key][0 if lang=='en' else 1]
            return template.format(*(v if key=='配置 {0} · {1}：{2}' and i==1 else _translate(v,lang,depth+1) for i,v in enumerate(match.groups())))
    for prefix in _PREFIXES:
        if text.startswith(prefix):return _translate(prefix,lang,depth+1)+_translate(text[len(prefix):],lang,depth+1)
    if '\n' in text:return '\n'.join(_translate(v,lang,depth+1) for v in text.split('\n'))
    if '；' in text:return ('; ' if lang=='en' else '；').join(_translate(v,lang,depth+1) for v in text.split('；'))
    return text

@lru_cache(maxsize=4096)
def translate(text,lang='zh'):
    return _translate(str(text),lang if lang in LANGUAGES else 'zh')

class LocalizedStringVar(tk.StringVar):
    """Keep the source message so changing languages never translates a translation."""
    def __init__(self,owner,value=''):
        self.owner=owner;self.source=str(value)
        super().__init__(owner.root,value=owner.tr(self.source));owner.localized_vars.append(self)
    def set(self,value):
        self.source=str(value);super().set(self.owner.tr(self.source))
    def refresh(self):super().set(self.owner.tr(self.source))

class LocalizedChoice:
    """Translated combobox labels backed by unchanged canonical experiment values."""
    def __init__(self,owner,widget,canonical,values):
        self.owner=owner;self.widget=widget;self.canonical=canonical;self.values=tuple(values)
        self.display=tk.StringVar(owner.root);widget.configure(textvariable=self.display)
        canonical.trace_add('write',lambda *_:self.refresh())
        widget.bind('<<ComboboxSelected>>',self.select,add='+');self.refresh()
    def refresh(self):
        self.widget.configure(values=[self.owner.tr(v) for v in self.values]);self.display.set(self.owner.tr(self.canonical.get()))
    def select(self,event=None):
        index=self.widget.current()
        if index>=0:self.canonical.set(self.values[index])

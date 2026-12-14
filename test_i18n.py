"""Translation checks, including preservation of canonical experimental values."""
import copy,json,re,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from i18n import CATALOG,translate
from model import Project
from storage import Session
from report import generate

class TranslationTests(unittest.TestCase):
    def test_all_catalog_placeholders_are_preserved(self):
        for key,values in CATALOG.items():
            for value in values:
                self.assertEqual(sorted(re.findall(r'\{\d+\}',key)),sorted(re.findall(r'\{\d+\}',value)),key)
    def test_dynamic_status_and_result_translation(self):
        self.assertEqual(translate('#2 COMPLETE / PASS，数据已保存','en'),'#2 Complete / Pass, data saved')
        self.assertIn('完了',translate('#2 COMPLETE / PASS，数据已保存','ja'))
    def test_configuration_name_is_opaque(self):
        text='配置 C01 · 单天线正对：Ant1 高度1m，朝向0°，俯仰0°'
        self.assertIn('单天线正对',translate(text,'en'))
        self.assertIn('height 1m',translate(text,'en'))
    def test_unknown_text_and_epcs_are_preserved(self):
        value='E282403D000218DB0476532B'
        for language in ('zh','en','ja'):self.assertEqual(translate(value,language),value)
    def test_report_language_and_special_characters_round_trip(self):
        with tempfile.TemporaryDirectory() as d:
            p=Project();p.data['name']='用户 <test> & 日本語 </script>'
            before=copy.deepcopy(p.data);session=Session(d,p.data,True)
            try:
                for lang in ('zh','en','ja'):
                    html=generate(session,p.data,lang).read_text()
                    self.assertIn(f'data-ui-language="{lang}"',html)
                    payload=json.JSONDecoder().raw_decode(html.split('const DATA=',1)[1])[0]
                    self.assertEqual(payload['project'],before)
                    self.assertEqual(payload['language'],lang)
                    self.assertNotIn('__TRANSLATIONS__',html)
                    self.assertNotIn('__I18N_BOOTSTRAP__',html)
                    self.assertNotIn('<script src=',html)
                self.assertEqual(p.data,before)
            finally:session.close()

class DesktopLanguageTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        import app
        self.temp=tempfile.TemporaryDirectory();self.root_patch=patch.object(app,'ROOT',Path(self.temp.name));self.root_patch.start()
        try:self.root=tk.Tk()
        except tk.TclError as e:self.root_patch.stop();self.temp.cleanup();self.skipTest(str(e))
        self.root.withdraw();self.gui=app.App(self.root,True,Path(self.temp.name)/'logs',language='zh')
    def tearDown(self):
        self.gui.close();self.root_patch.stop();self.temp.cleanup()
    def test_switch_preserves_inputs_conditions_and_choice_values(self):
        g=self.gui;before=copy.deepcopy(g.project.data);g.geo_vars['horizontal_m'].set('35');g.env_var.set('26.5')
        for language,label in [('en','English'),('ja','日本語'),('zh','中文')]:
            g.language_var.set(label);g.change_language()
            self.assertEqual(g.project.data,before)
            self.assertEqual(g.geo_vars['horizontal_m'].get(),'35');self.assertEqual(g.env_var.get(),'26.5')
            self.assertEqual(g.mode_var.get(),'演示模式');self.assertEqual(g.vars['rotation_axis'].get(),'绕竖直轴左右转')
            self.assertEqual(json.loads((Path(self.temp.name)/'ui_preferences.json').read_text())['language'],language)
        g.language_var.set('English');g.change_language()
        for widget,_ in g.static_texts:self.assertIsNone(re.search('[\u4e00-\u9fff]',str(widget.cget('text'))))
        self.assertEqual(g.folder_var.get(),'Experiment folder not created yet')
    def test_translated_choice_writes_canonical_rotation(self):
        g=self.gui;g.language_var.set('English');g.change_language();choice=g.localized_choices[1]
        choice.widget.current(1);choice.select();self.assertEqual(g.vars['rotation_axis'].get(),'上下倾斜')
    def test_validation_dialog_uses_selected_language(self):
        g=self.gui;g.language_var.set('日本語');g.change_language()
        with patch('app.messagebox.showerror') as error:
            g.start_cooling();self.assertEqual(error.call_args.args[0],'設定を確認してください')
            self.assertIn('周囲温度',error.call_args.args[1])

if __name__=='__main__':unittest.main()

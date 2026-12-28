"""伺服器回給網頁的錯誤訊息都要有英文；對照表在 app/static/i18n.en.js。"""
import ast
import re
from pathlib import Path

APP = Path(__file__).resolve().parent.parent/'app'


def test_every_error_has_english():
    keys = set(re.findall(r"'((?:[^'\\]|\\.)*)':",(APP/'static/i18n.en.js').read_text(encoding='utf-8')))
    missing = []
    for path in APP.glob('*.py'):
        if path.name in ('tools.py','menu_crawler.py'):   # 前者的錯誤只回給 AI，後者只算進失敗家數
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if not (isinstance(node,ast.Raise) and isinstance(node.exc,ast.Call)):
                continue
            for arg in node.exc.args:
                text = ''.join(v.value if isinstance(v,ast.Constant) else '{}' for v in arg.values) if isinstance(arg,ast.JoinedStr) else getattr(arg,'value','')
                if isinstance(text,str) and re.search('[\u4e00-\u9fff]',text) and text not in keys:
                    missing.append(f'{path.name}: {text}')
    assert not missing

"""把巷口的查詢工具接給支援 MCP 的 AI（Claude Code、Claude Desktop…）。

MCP 的 stdio 介面：一行一個 JSON-RPC 訊息。工具的說明和執行都在網站那邊，這支只負責轉接，
所以改工具不用改這裡，也不需要安裝任何套件。

    claude mcp add food -- python /path/to/food-finder/food_mcp.py
"""
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

# 網站放在反向代理後面時，用 FOOD_HOST 指定網域。
API = os.environ.get('FOOD_API') or 'http://127.0.0.1:8002'
HOST = os.environ.get('FOOD_HOST','')
HTTP = build_opener(ProxyHandler({}))
VERSIONS = ('2025-06-18','2025-03-26','2024-11-05')


def request(path, data=None, timeout=55):
    headers = {'Content-Type':'application/json',**({'Host':HOST} if HOST else {})}
    body = None if data is None else json.dumps(data).encode()
    with HTTP.open(Request(API+path,data=body,headers=headers),timeout=timeout) as res:
        return json.load(res)


def use(name, arguments):
    try:
        result = request('/api/tools/'+quote(name,safe=''),dict(arguments=arguments,ask=os.environ.get('FOOD_ASK','')))
        return dict(content=[dict(type='text',text=json.dumps(result,ensure_ascii=False))],isError=False)
    except HTTPError as exc:
        try:
            text = json.load(exc)['detail']
        except (ValueError,KeyError,TypeError):
            text = f'網站回應 {exc.code}'
    except (URLError,OSError):
        text = '連不上巷口網站，請確認它有在執行。'
    # 錯誤要讓模型看到原因，它才能改參數再試；不當成協定錯誤。
    return dict(content=[dict(type='text',text=str(text))],isError=True)


def handle(message):
    method, params = message.get('method'), message.get('params') or {}
    if method=='initialize':
        asked = params.get('protocolVersion')
        return dict(protocolVersion=asked if asked in VERSIONS else VERSIONS[0],capabilities={'tools':{}},
                    serverInfo=dict(name='food-finder',version='1.0'))
    if method=='ping':
        return {}
    if method=='tools/list':
        return dict(tools=request('/api/tools'))
    if method=='tools/call':
        return use(params['name'],params.get('arguments') or {})
    raise LookupError(method)


def main():
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8',newline='\n')
    for line in sys.stdin:
        if not line.strip():
            continue
        key = None
        try:
            message = json.loads(line)
            if 'id' not in message:      # 通知不用回
                continue
            key = message['id']
            reply = dict(result=handle(message))
        except LookupError as exc:
            reply = dict(error=dict(code=-32601,message=f'不支援 {exc}'))
        except ValueError:
            reply = dict(error=dict(code=-32700,message='不是有效的 JSON'))
        except Exception as exc:
            reply = dict(error=dict(code=-32603,message=f'{type(exc).__name__}: {exc}'))
        print(json.dumps(dict(jsonrpc='2.0',id=key,**reply),ensure_ascii=False),flush=True)


if __name__=='__main__':
    main()

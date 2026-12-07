"""Inside an offline disposable container: original CLI -> local fake receiver.

This checks native input shape only. It does not qualify model parameters,
the production gateway, OAuth, memory efficacy or the formal benchmark.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hashlib
import json
import os
import subprocess
import threading
import uuid


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def normalized_prefix(messages):
    output=json.loads(json.dumps(messages))
    controls=[]
    valid=True
    for mi,message in enumerate(output):
        content=message.get('content')
        if not isinstance(content,list): continue
        for bi,block in enumerate(content):
            if isinstance(block,dict) and block.get('type')=='text' and 'cache_control' in block:
                control=block['cache_control']; controls.append({'message':mi,'block':bi,'value':control})
                if control!={'type':'ephemeral'}: valid=False
                block.pop('cache_control')
    return output,controls,valid


def metadata_only(value):
    if isinstance(value,list): return [metadata_only(v) for v in value]
    if isinstance(value,dict): return {k:({'text_sha256':sha(v),'text_bytes':len(v.encode())} if k=='text' and isinstance(v,str) else metadata_only(v)) for k,v in value.items()}
    return value


def main():
    inputs = json.loads(Path('/opt/lesson-canary/inputs.json').read_text())
    rows = []
    for item in inputs:
        received = []
        expected = item['input']

        class Receiver(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.end_headers(); self.wfile.write(b'{}')

            def do_POST(self):
                size = int(self.headers.get('Content-Length', 0))
                if size > 2_000_000:
                    self.send_error(413); return
                data = json.loads(self.rfile.read(size))
                if '/count_tokens' in self.path:
                    self.send_response(200); self.send_header('Content-Type', 'application/json')
                    self.end_headers(); self.wfile.write(b'{"input_tokens":1}'); return
                if '/messages' not in self.path:
                    self.send_response(200); self.send_header('Content-Type', 'application/json')
                    self.end_headers(); self.wfile.write(b'{}'); return
                messages = data.get('messages', [])
                first = next((m for m in messages if m.get('role') == 'user'), {})
                content = first.get('content')
                blocks = ([content] if isinstance(content, str) else
                    [b.get('text') for b in content if isinstance(b, dict) and b.get('type') == 'text']
                    if isinstance(content, list) else [])
                matches = [text for text in blocks if text == expected]
                prefix=messages[:messages.index(first)+1]
                normalized,controls,valid=normalized_prefix(prefix)
                normalized_blocks=normalized[-1].get('content')
                normalized_block=next((b for b in normalized_blocks if isinstance(b,dict) and b.get('text')==expected), normalized_blocks) if isinstance(normalized_blocks,list) else normalized_blocks
                received.append({'cache_controls':controls,'cache_normalization_valid':valid,
                    'metadata_only_prefix':metadata_only(prefix),
                    'normalized_anchor_block_sha256':sha(json.dumps(normalized_block,ensure_ascii=False,separators=(',',':'))),
                    'normalized_prefix_sha256':sha(json.dumps(normalized,ensure_ascii=False,separators=(',',':'))),
                    'sequence': len(received) + 1,
                    'first_user_content_kind': 'string' if isinstance(content, str) else 'blocks',
                    'exact_native_input_matches': len(matches),
                    'matched_block_sha256': sha(matches[0]) if len(matches) == 1 else None,
                    'native_input_subsequence_count': sum(t.count(expected) for t in blocks if isinstance(t, str)),
                    'anchor_block_sha256': sha(json.dumps(next((b for b in content if isinstance(b,dict) and b.get('text')==expected), content),ensure_ascii=False,separators=(',',':'))),
                    'first_user_prefix_sha256': sha(json.dumps(messages[:messages.index(first)+1],ensure_ascii=False,separators=(',',':'))),
                    'tool_result_count': sum(b.get('type')=='tool_result' for m in messages if isinstance(m.get('content'),list) for b in m['content'] if isinstance(b,dict))})
                message = {'id': 'msg_offline_canary', 'type': 'message', 'role': 'assistant',
                    'model': 'claude-sonnet-4-5', 'content': [{'type': 'text', 'text': 'CANARY_OK'}],
                    'stop_reason': 'end_turn', 'stop_sequence': None,
                    'usage': {'input_tokens': 1, 'output_tokens': 1}}
                if len(received)==1:
                    tools={t.get('name') for t in data.get('tools',[]) if isinstance(t,dict)}
                    if 'Bash' not in tools: self.send_error(500); return
                    message['content']=[{'type':'tool_use','id':'toolu_offline_canary','name':'Bash','input':{'command':'printf CANARY_TOOL_OK','description':'Run a local harmless canary printf'}}]
                    message['stop_reason']='tool_use'
                self.send_response(200)
                if data.get('stream'):
                    self.send_header('Content-Type', 'text/event-stream'); self.end_headers()
                    start = dict(message, content=[], stop_reason=None, usage={'input_tokens': 1, 'output_tokens': 0})
                    events = [
                        ('message_start', {'type': 'message_start', 'message': start}),
                        ('content_block_start', {'type': 'content_block_start', 'index': 0,
                            'content_block': {'type': 'text', 'text': ''}}),
                        ('content_block_delta', {'type': 'content_block_delta', 'index': 0,
                            'delta': {'type': 'text_delta', 'text': 'CANARY_OK'}}),
                        ('content_block_stop', {'type': 'content_block_stop', 'index': 0}),
                        ('message_delta', {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn',
                            'stop_sequence': None}, 'usage': {'output_tokens': 1}}),
                        ('message_stop', {'type': 'message_stop'})]
                    if len(received)==1:
                        block=message['content'][0]
                        events[1]=('content_block_start',{'type':'content_block_start','index':0,'content_block':{'type':'tool_use','id':block['id'],'name':'Bash','input':{}}})
                        events[2]=('content_block_delta',{'type':'content_block_delta','index':0,'delta':{'type':'input_json_delta','partial_json':json.dumps(block['input'])}})
                        events[4][1]['delta']['stop_reason']='tool_use'
                    for event, payload in events:
                        self.wfile.write(('event: ' + event + '\ndata: ' + json.dumps(payload) + '\n\n').encode())
                    self.wfile.flush()
                else:
                    self.send_header('Content-Type', 'application/json'); self.end_headers()
                    self.wfile.write(json.dumps(message).encode())

        server = ThreadingHTTPServer(('127.0.0.1', 0), Receiver)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        session = str(uuid.uuid4())
        home = Path('/tmp') / ('lesson-canary-' + session); home.mkdir()
        env = {**os.environ, 'HOME': str(home), 'ANTHROPIC_BASE_URL': 'http://127.0.0.1:' + str(server.server_port),
            'ANTHROPIC_AUTH_TOKEN': 'offline-canary-virtual-token', 'CLAUDE_CONFIG_DIR': str(home / '.claude'),
            'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1', 'DISABLE_AUTOUPDATER': '1', 'ENABLE_PROMPT_CACHING_1H': '1'}
        env.pop('ANTHROPIC_API_KEY', None); env.pop('CLAUDE_CODE_OAUTH_TOKEN', None)
        command = ['/usr/local/bin/claude', '--print', '--output-format', 'stream-json', '--verbose',
            '--include-hook-events', '--permission-mode', 'bypassPermissions', '--dangerously-skip-permissions',
            '--model', 'claude-sonnet-4-5', '--session-id', session, '--', expected]
        error = None
        try:
            result = subprocess.run(command, env=env, capture_output=True, timeout=45, text=True)
            code = result.returncode
            output_sha = sha(result.stdout); stderr_sha = sha(result.stderr)
            success = any(json.loads(line).get('type') == 'result'
                          and json.loads(line).get('is_error') is False
                          for line in result.stdout.splitlines() if line.startswith('{'))
        except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
            code = None; output_sha = stderr_sha = None; success = False; error = type(exc).__name__
        finally:
            server.shutdown(); server.server_close(); thread.join(timeout=2)
        passed = (code == 0 and success and len(received)==2 and received[-1]['tool_result_count']>0
            and all(r['cache_normalization_valid'] for r in received) and len({r['normalized_anchor_block_sha256'] for r in received})==1
            and len({r['normalized_prefix_sha256'] for r in received})==1
            and all(r['exact_native_input_matches'] == r['native_input_subsequence_count'] == 1
                    and r['matched_block_sha256'] == sha(expected) for r in received))
        rows.append({'case': item['case'], 'status': 'PASS' if passed else 'FAIL', 'native_exit_code': code,
            'native_result_success': success, 'native_session_id': session, 'native_input_sha256': sha(expected),
            'native_input_bytes': len(expected.encode()), 'received': received, 'exception_type': error,
            'stdout_sha256': output_sha, 'stderr_sha256': stderr_sha})
    print(json.dumps({'schema': 'rsi-memory-v1.claude-native-input-local-receiver-canary/v4',
        'status': 'PASS' if all(r['status'] == 'PASS' for r in rows) else 'FAIL', 'rows': rows,
        'external_network': False, 'real_credentials_used': False, 'real_provider_called': False,
        'formal_evaluations': 0, 'scope': 'Extended TTL local SDK reproduction only; old ephemeral-only comparison remains intentionally strict. Not gateway/profile/model/task qualification.'}, sort_keys=True))


if __name__ == '__main__':
    main()

"""Synthetic conversation across cold cloud fallback and warm local execution."""
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request

from http_regression import until
from hybrid_regression import Local, Cloud, allow_warm, warm_started, ready


def main():
    exe = pathlib.Path(sys.argv[1]).resolve()
    servers = [http.server.ThreadingHTTPServer(('127.0.0.1', 0), cls) for cls in (Local, Cloud)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{sock.getsockname()[1]}'
    token = 'history-test-management-token-32-characters'
    inference_token = 'history-test-inference-token-32-characters'
    inference_auth = {'Authorization': 'Bearer ' + inference_token}
    admin_auth = {'Authorization': 'Bearer ' + token}

    def call(path, body=None, headers=None, method=None):
        req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                     headers={'Content-Type': 'application/json', **(headers or {})}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=25) as response:
                return response.status, json.loads(response.read()), response.headers
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read()), error.headers

    def chat(messages, source='synthetic', tools=None, **headers):
        return call('/api/chat', {'model': 'gateway-instant:latest', 'messages': messages, 'stream': False, **({'tools': tools} if tools else {})},
                    {'X-Gateway-Source': source, **inference_auth, **headers})

    def history():
        status, doc, _ = call('/gateway/manage/history?limit=100', headers={'Authorization': 'Bearer ' + token})
        assert status == 200, doc
        return doc['requests']

    def row(request_id):
        until(lambda: any(r['id'] == request_id for r in history()))
        return next(r for r in history() if r['id'] == request_id)

    def msg(role, content):
        return {'role': role, 'content': content}

    with tempfile.TemporaryDirectory() as temp:
        cache = pathlib.Path(temp) / 'cache'
        env = dict(os.environ, ASPNETCORE_ENVIRONMENT='Production', Urls=url,
                   Gateway__Upstream=f'http://127.0.0.1:{servers[0].server_port}/', Gateway__Mac='02:00:00:00:00:01',
                   Gateway__Broadcast='127.0.0.1', Gateway__CacheDirectory=str(cache),
                   Management__Token=token, Inference__Token=inference_token, Routing__LocalModel='fake:latest', Routing__CloudEnabled='true',
                   Routing__CloudModel='mock-cloud', Routing__CloudApiKey='mock-only', Routing__SpeculativeHandoverEnabled='false',
                   Routing__CloudEndpoint=f'http://127.0.0.1:{servers[1].server_port}/v1/chat/completions')
        with open(pathlib.Path(temp) / 'gateway.log', 'w+') as log:
            proc = subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                until(lambda: call('/health')[0] == 200)
                assert call('/api/tags')[0] == 401
                assert call('/api/tags', headers=admin_auth)[0] == 401
                assert call('/api/tags', headers=inference_auth)[0] == 200
                assert call('/gateway/manage/settings', headers=inference_auth)[0] == 401
                assert call('/api/chat', {'model':'gateway-instant:latest','messages':[msg('user','unauthorized')], 'stream':False})[0] == 401
                code, doc, headers = chat([msg('system','time1'),msg('user','synthetic-private-marker')])
                assert code == 200 and doc['message']['content'] == 'cloud'
                assert warm_started.wait(5) and not ready.is_set()
                first = row(headers['X-Gateway-Request-Id'])
                assert first['route'] == 'cloud' and first['conversationAttribution'] == 'inferred'
                assert first['firstByteSeconds'] >= 0 and first['executionSeconds'] >= first['firstByteSeconds']
                assert first['sharedWarmup']['finished'] is False
                assert 'synthetic-private-marker' not in json.dumps(first)
                tool_def = [{'type': 'function', 'function': {'name': 'read_test', 'parameters': {'type': 'object', 'properties': {}}}}]
                code, tool_doc, headers = chat([msg('user','synthetic tool question')], tools=tool_def)
                assert code == 200 and tool_doc['message']['tool_calls']
                tool_first = row(headers['X-Gateway-Request-Id'])
                allow_warm.set()
                until(lambda: call('/gateway/queue')[1]['localModelReady'] and not call('/gateway/queue')[1]['active'])
                code, doc, headers = chat([msg('system','time2'),msg('user','synthetic-private-marker'),msg('assistant','cloud'),msg('user','followup')])
                assert code == 200 and doc['message']['content'] == 'local'
                second = row(headers['X-Gateway-Request-Id'])
                assert second['route'] == 'local' and second['conversationId'] == first['conversationId']
                assert second['queueWaitSeconds'] >= 0 and second['firstByteSeconds'] >= 0 and second['estimatedApiCostUsd'] == 0
                code, _, headers = chat([msg('user','synthetic tool question'), tool_doc['message'], msg('tool','synthetic tool result')], tools=tool_def)
                assert code == 200
                tool_second = row(headers['X-Gateway-Request-Id'])
                assert not tool_first['hasContent'] and not tool_second['hasContent']
                assert tool_first['toolRounds']==0 and tool_second['toolRounds']==1
                assert tool_second['route'] == 'local' and tool_second['conversationId'] == tool_first['conversationId']
                code, _, headers = chat([msg('user','standalone')], **{'X-Gateway-Conversation-Id': 'explicit-123'})
                assert code == 200
                explicit = row(headers['X-Gateway-Request-Id'])
                assert explicit['conversationId'] == 'explicit-123' and explicit['conversationAttribution'] == 'explicit'
                assert call('/gateway/manage/history')[0] == 401
                assert 'synthetic-private-marker' not in json.dumps(history())
                assert not first['hasContent']
                feedback_path='/gateway/manage/history/' + first['id'] + '/feedback'
                def rate(label, auth=admin_auth):
                    return call(feedback_path, {'rating':label}, auth, 'PUT')[0]
                assert rate('correct',inference_auth)==401
                assert rate('free text')==400
                assert rate('cut_off')==200
                assert row(first['id'])['feedback']['rating']=='cut_off'
                assert rate('correct')==200
                counts=call('/gateway/manage/performance', {}, admin_auth)[1]['after']['counts']
                assert counts['rated']==counts['rating_correct']==1
                assert rate(None)==200 and row(first['id'])['feedback'] is None
                content_path = '/gateway/manage/history/' + first['id'] + '/content'
                assert call(content_path, headers=inference_auth)[0] == 401
                assert call(content_path, headers=admin_auth)[1]['promptText'] is None
                until(lambda: not call('/gateway/queue')[1]['active'])
                code, settings, _ = call('/gateway/manage/settings', headers=admin_auth)
                assert code == 200 and settings['settings']['historyContentEnabled'] is False
                settings['settings']['historyContentEnabled'] = True
                assert call('/gateway/manage/settings', {'revision':settings['revision'],'settings':settings['settings']}, admin_auth, 'PUT')[0] == 200
                until(lambda: call('/gateway/queue')[1]['localModelReady'])
                code, doc, headers = chat([msg('system','do-not-retain-system'),msg('user','old-user-text'),msg('assistant','old-answer'),msg('user','capture-latest-user')])
                assert code == 200 and doc['message']['content'] == 'local'
                captured = row(headers['X-Gateway-Request-Id'])
                assert captured['hasContent'] and captured['promptText'] is None and captured['responseText'] is None
                content_path = '/gateway/manage/history/' + captured['id'] + '/content'
                status, content, _ = call(content_path, headers=admin_auth)
                assert status == 200 and content['promptText'] == 'capture-latest-user' and content['responseText'] == 'local', content
                assert 'old-user-text' not in json.dumps(content) and 'do-not-retain-system' not in json.dumps(content)
                assert call('/gateway/manage/history/' + captured['id'], headers=admin_auth, method='DELETE')[0] == 200
                assert call(content_path, headers=admin_auth)[0] == 404
                code, _, headers = chat([
                    msg('user', 'synthetic tool question'),
                    tool_doc['message'],
                    msg('tool', 'private-tool-result' + 'x' * 3000),
                ], tools=tool_def)
                assert code == 200
                followup = row(headers['X-Gateway-Request-Id'])
                assert followup['hasContent'] and followup['toolResults'] is None
                assert 'private-tool-result' not in json.dumps(history())
                path = '/gateway/manage/history/' + followup['id'] + '/content'
                status, content, _ = call(path, headers=admin_auth)
                assert status == 200 and content['promptText'] is None
                result = content['toolResults'][0]
                assert result['name'] == 'read_test'
                assert result['content'] == ('private-tool-result' + 'x' * 3000)[:2048] + ' [truncated]'
                print('Request timing, conversation correlation, inference auth separation and opt-in content retention passed.')
            except BaseException:
                log.seek(0)
                print(log.read(), file=sys.stderr)
                raise
            finally:
                allow_warm.set()
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                for server in servers:
                    server.shutdown()
                    server.server_close()


if __name__ == '__main__':
    main()

"""Exercise the published gateway with two independent mock providers; no GPU/API charges."""
from collections import deque
import concurrent.futures
from mock_http import read_request_body
import http.server
import http.client
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

from http_regression import until

ready = threading.Event()
fail_probe = threading.Event()
probe_failed = threading.Event()
warm_started = threading.Event()
allow_warm = threading.Event()
stream_first = threading.Event()
stream_finish = threading.Event()
preempt_started = threading.Event()
preempt_finish = threading.Event()
race_tool_started = threading.Event()
race_tool_release = threading.Event()
prefix_started = threading.Event()
prefix_release = threading.Event()
prefix_finish = threading.Event()
local_calls, cloud_calls = [], []
warm_contexts = []
resident_context = 4096
lock = threading.Lock()
wire_log = deque(maxlen=80)


def msg(role, content):
    return {"role": role, "content": content}


def ndjson(content, done=False, **extra):
    return (json.dumps({"message": msg("assistant", content), "done": done, **extra}) + "\n").encode()


class MockServer(http.server.ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def body(self):
        return json.loads(read_request_body(self))

    def reply(self, body, status=200):
        data = json.dumps(body).encode()
        wire_log.append((type(self).__name__, self.command, self.path, status))
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True

    def start_stream(self, content_type, status=200):
        wire_log.append((type(self).__name__, self.command, self.path, status, 'stream'))
        self.close_connection = True
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Connection', 'close')
        self.end_headers()


class Local(Handler):
    def do_GET(self):
        if self.path=='/api/ps' and fail_probe.is_set():
            fail_probe.clear(); self.reply({'error':'transient probe failure'},503); probe_failed.set(); return
        self.reply({'models': [{'name': 'fake:latest', 'context_length': resident_context}] if ready.is_set() else [], 'version': 'mock'})

    def do_POST(self):
        global resident_context
        body = self.body()
        if self.path == '/api/generate' and body.get('prompt') == '':
            warm_contexts.append(body.get('options', {}).get('num_ctx',4096))
            warm_started.set()
            if not allow_warm.wait(20):
                self.reply({'error': 'warm blocked'}, 503)
                return
            resident_context=warm_contexts[-1]
            ready.set()
            self.reply({'done': True})
            return
        messages = body['messages']
        if 'num_ctx' in body.get('options', {}) and body['options']['num_ctx'] != resident_context:
            self.reply({'error':'fixture runner options mismatch'},400); return
        prompt = messages[-1]['content']
        with lock:
            local_calls.append(body)
        if self.path=='/v1/chat/completions':
            if prompt=='openai stream winner':
                self.start_stream('text/event-stream')
                events=[{'choices':[{'index':0,'delta':{'role':'assistant','content':'openai local'},'finish_reason':None}]}, {'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}]
                try:
                    for event in events:
                        self.wfile.write(('data: '+json.dumps(event)+'\n\n').encode()); self.wfile.flush()
                    self.wfile.write(b'data: [DONE]\n\n'); self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass
            else:
                self.reply({'choices':[{'index':0,'message':msg('assistant','openai local'),'finish_reason':'stop'}]})
            return
        if prompt == 'background preempt':
            preempt_started.set(); preempt_finish.wait(10); result='discarded background'
        elif prompt == 'slow divergent answer':
            time.sleep(1.4)
            result = 'Hamburg'
        elif prompt == 'What to visit there?':
            assert any(m == msg('assistant', 'Berlin') for m in messages), messages
            assert not any(m.get('content') == 'Hamburg' for m in messages), messages
            # Cloud completes ~0.6s. The default 10% grace is 60ms; a clear
            # local victory avoids timing-flaky HTTP-boundary assertions.
            time.sleep(0.06)
            result = 'Brandenburg Gate'
        elif prompt == 'pinned fast':
            result = 'local pinned'
        elif prompt == 'long poem':
            assert body.get('stream') is True, body
            self.start_stream('application/x-ndjson')
            try:
                for part in ('First verse. ', 'Second verse. ', 'Third verse. '):
                    self.wfile.write(ndjson(part)); self.wfile.flush(); time.sleep(1.3)
                self.wfile.write(ndjson('End.',True,prompt_eval_count=10,eval_count=20)); self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass
            return
        elif prompt == 'pinned too slow':
            time.sleep(5)
            result = 'discarded slow local'
        elif prompt == 'local unavailable':
            ready.clear()
            self.reply({'error': 'not loaded'}, 503)
            return
        elif prompt == 'prefix probe':
            prefix_started.set()
            if not prefix_release.wait(10):
                self.reply({'error':'prefix fixture blocked'},503); return
            self.start_stream('application/x-ndjson')
            try:
                self.wfile.write(ndjson('Discard this text. ')); self.wfile.flush()
                if prefix_finish.wait(10):
                    self.wfile.write(ndjson('End.',True,prompt_eval_count=10,eval_count=2)); self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass
            return
        elif prompt == 'race tool':
            race_tool_started.set()
            if not race_tool_release.wait(10):
                self.reply({'error':'tool race fixture was not released'}, 503)
                return
            self.reply({'done': True, 'message': {'role':'assistant','content':'','tool_calls':[{'function':{'name':'turn_on','arguments':{'entity_id':'light.test'}}}]}})
            return
        elif prompt == 'stream winner':
            self.start_stream('application/x-ndjson')
            try:
                self.wfile.write(ndjson('first ')); self.wfile.flush(); stream_first.set()
                if stream_finish.wait(10):
                    self.wfile.write(ndjson('last',True,prompt_eval_count=10,eval_count=2)); self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            return
        elif prompt == 'context overflow':
            self.reply({'error':'the prompt is longer than the context length currently available to the model; private marker'},400); return
        elif prompt == 'invalid local':
            self.reply({'done': False, 'message':msg('assistant','unfinished')})
            return
        else:
            result = 'local result'
        self.reply({'done': True,'message':msg('assistant',result),'prompt_eval_count':10,'prompt_eval_cached_count':7,'eval_count':3,'load_duration':1000000,'prompt_eval_duration':2000000,'eval_duration':3000000})


class Cloud(Handler):
    def do_POST(self):
        body=self.body()
        assert self.headers['Authorization']=='Bearer mock-only'
        with lock:
            cloud_calls.append(body)
        prompt=body['messages'][-1]['content']
        if prompt in ('What to visit there?', 'stream winner', 'local unavailable', 'openai stream winner', 'openai pinned', 'background preempt'):
            time.sleep(0.6)
        if prompt=='prefix probe':
            if not prefix_started.wait(5):
                self.reply({'error':'local prefix candidate not dispatched'},503); return
            answer='canonical prefix'
        elif prompt=='race tool':
            if not race_tool_started.wait(5):
                self.reply({'error':'local tool candidate never dispatched'}, 503)
                return
            answer='no tool needed'
        elif prompt=='pinned too slow':
            answer='cloud timeout fallback'
        elif prompt=='local unavailable':
            answer='cloud recovery'
        else:
            answer='Berlin'
        if body.get('stream'):
            self.start_stream('text/event-stream')
            try:
                for event in [{'choices':[{'index':0,'delta':{'role':'assistant','content':answer},'finish_reason':None}]},{'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]}]:
                    self.wfile.write(('data: '+json.dumps(event)+'\n\n').encode()); self.wfile.flush()
                self.wfile.write(b'data: [DONE]\n\n'); self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError): pass
        else: self.reply({'choices':[{'message':msg('assistant',answer),'finish_reason':'stop'}], 'usage':{'prompt_tokens':5,'completion_tokens':2}})


def main():
    global resident_context
    exe=pathlib.Path(sys.argv[1]).resolve()
    servers=[MockServer(('127.0.0.1',0),cls) for cls in (Local,Cloud)]
    for server in servers:
        threading.Thread(target=server.serve_forever,daemon=True).start()
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0)); url=f'http://127.0.0.1:{sock.getsockname()[1]}'
    admin={'Authorization':'Bearer handover-regression-test-token-123456789'}
    agent={'Authorization':'Bearer handover-regression-agent-token-123456789'}

    def request(path,body=None,headers=None,method=None):
        return urllib.request.Request(url+path,data=None if body is None else json.dumps(body).encode(),headers={'Content-Type':'application/json',**(headers or {})},method=method)

    def call(path,body=None,headers=None,method=None):
        try:
            with urllib.request.urlopen(request(path,body,headers,method),timeout=15) as response:
                return response.status,json.loads(response.read()),response.headers
        except urllib.error.HTTPError as error:
            return error.code,json.loads(error.read()),error.headers

    def chat(messages, source='handover', headers=None, **extra):
        return call('/api/chat',{'model':'gateway-instant:latest','messages':messages,'stream':False,**extra},{'X-Gateway-Source':source,**(headers or {})})

    def idle():
        queue=call('/gateway/queue')[1]
        return not queue['active'] and not queue['cloudActive']

    def row(headers):
        rid=headers['X-Gateway-Request-Id']
        def rows():
            return call('/gateway/manage/history?limit=100',headers=admin)[1]['requests']
        until(lambda:any(r['id']==rid for r in rows()))
        return next(r for r in rows() if r['id']==rid)

    def success(result, route, text):
        code,body,headers=result
        if code!=200:
            # Include the admission reason and cleanup state in the CI log.
            print('Failed inference queue:',call('/gateway/queue')[1],file=sys.stderr)
            if headers.get('X-Gateway-Request-Id'):
                print('Failed inference history:',row(headers),file=sys.stderr)
        assert code==200 and headers['X-Gateway-Route']==route and body['message']['content']==text, (code,body,dict(headers))
        return headers

    with tempfile.TemporaryDirectory() as temp:
        env=dict(os.environ, ASPNETCORE_ENVIRONMENT='Production',Urls=url,Gateway__Upstream=f'http://127.0.0.1:{servers[0].server_port}/',Gateway__Mac='02:00:00:00:00:01',Gateway__Broadcast='127.0.0.1',Gateway__CacheDirectory=str(pathlib.Path(temp)/'cache'),Management__Token=admin['Authorization'].split()[1],PowerAgent__Token=agent['Authorization'].split()[1],Routing__LocalModel='fake:latest',Routing__CloudEnabled='true',Routing__CloudModel='mock-cloud',Routing__CloudApiKey='mock-only',Routing__CloudEndpoint=f'http://127.0.0.1:{servers[1].server_port}/v1/chat/completions')
        with open(pathlib.Path(temp)/'gateway.log','w+') as log:
            proc=subprocess.Popen([str(exe)],cwd=exe.parent,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                until(lambda:call('/health')[0]==200)
                # Cold cloud fallback must not wait for blocked model preload.
                success(chat([msg('user','cold')]),'cloud','Berlin')
                assert warm_started.wait(5) and not ready.is_set()
                allow_warm.set()
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                # A resident 4096 runner is incompatible with an explicit 16384
                # request. Two cloud-winning requests must share one correct load.
                warm_started.clear(); allow_warm.clear()
                before_loads=len(warm_contexts)
                # HA serializes NumberSelector results as a floating-point JSON
                # number. Both warm-up and actual inference must use integers.
                requested={'num_ctx':16384.0}
                context_turn=[msg('user','larger context')]
                first_context=row(success(chat(context_turn,options=requested),'cloud','Berlin'))
                assert first_context.get('localReadyWaitSeconds') is None,first_context
                assert warm_started.wait(5) and type(warm_contexts[-1]) is int and warm_contexts[-1]==16384,warm_contexts
                context_turn += [msg('assistant','Berlin'),msg('user','while context loads')]
                second_context=row(success(chat(context_turn,options=requested),'cloud','Berlin'))
                assert second_context.get('localReadyWaitSeconds') is None,second_context
                assert first_context['sharedWarmup']['id']==second_context['sharedWarmup']['id'],(first_context,second_context)
                assert len(warm_contexts)==before_loads+1,warm_contexts
                allow_warm.set()
                until(lambda: call('/gateway/status')[1].get('runnerContext',{}).get('loadedContext')==16384 and idle())
                state=call('/gateway/status')[1]['runnerContext']
                assert state['compatible'] and state['contextVerified'] and state['learnedContext']==16384 and state['effectiveContext']==16384,state
                assert state['sharedPreparationJoins']>=1,state
                count=len(cloud_calls)
                takeover=row(success(chat(context_turn+[msg('assistant','Berlin'),msg('user','model now resident')],options=requested),'local','local result'))
                assert takeover['handover']['mode']=='resident_local_first' and takeover['handover']['localAffinityAfter'] and len(cloud_calls)==count,takeover
                assert takeover['promptEvalCachedCount']==7 and takeover['promptCacheHitPercent']==70 and takeover['uncachedPromptTokensPerSecond']==1500,takeover
                assert takeover['handover']['localCachedPromptTokens']==7 and takeover['handover']['localInputTokens']==10,takeover
                assert takeover['handover']['firstContentBudgetMilliseconds']==3000 and takeover['handover']['firstContentSampleCount']==0,takeover
                until(idle)
                with lock:
                    forwarded=next(body for body in reversed(local_calls) if body['messages'][-1]['content']=='model now resident')
                    assert type(forwarded['options']['num_ctx']) is int and forwarded['options']['num_ctx']==16384,forwarded['options']
                    before_local,before_cloud,before_warm=len(local_calls),len(cloud_calls),len(warm_contexts)
                for invalid in (16384.5, 0, -1, 2097153, '16384', True, None):
                    code,body,_=chat([msg('user','invalid numeric context')],options={'num_ctx':invalid})
                    assert code==400 and body.get('error')=='Invalid local num_ctx option.',(invalid,code,body)
                assert (len(local_calls),len(cloud_calls),len(warm_contexts))==(before_local,before_cloud,before_warm)
                until(idle)
                ctx_doc=json.loads((pathlib.Path(temp)/'cache.runner-context.json').read_text())
                assert any(e.get('Context')==16384 for e in ctx_doc.get('Entries',[])),ctx_doc
                # A local rejection must remain visible even after cloud success,
                # and raw upstream text must not be copied to metadata history.
                error_headers=success(chat([msg('user','context overflow')],options=requested),'cloud','Berlin')
                # A cloud win can be persisted before the losing local transport drains.
                until(lambda:row(error_headers)['handover']['localOutcome']!='background_warming')
                error_row=row(error_headers)
                assert error_row['handover']['localHttpStatus']==400,error_row
                assert 'context overflow' in error_row['handover']['localFailureDetail'].lower(),error_row
                assert 'private marker' not in json.dumps(error_row)
                until(idle)
                # Warm model, but slow first real inference: cloud answer is authoritative.
                first_messages=[msg('user','slow divergent answer')]
                first=row(success(chat(first_messages),'cloud','Berlin'))
                assert first['handover']['mode']=='speculative' and first['handover']['cloudAttempted']
                assert not first['handover']['localAffinityAfter']
                messages=first_messages+[msg('assistant','Berlin'),msg('user','What to visit there?')]
                second=row(success(chat(messages),'local','Brandenburg Gate'))
                assert second['conversationId']==first['conversationId'] and second['handover']['localAffinityAfter']
                assert second['reportedPromptEvalSeconds']==0.002
                messages += [msg('assistant','Brandenburg Gate'),msg('user','pinned fast')]
                count=len(cloud_calls)
                pinned=row(success(chat(messages),'local','local pinned'))
                assert pinned['handover']['localAffinityBefore'] and not pinned['handover']['cloudAttempted'] and len(cloud_calls)==count
                messages += [msg('assistant','local pinned'),msg('user','long poem')]
                count=len(cloud_calls)
                poem=row(success(chat(messages,tools=[{'type':'function','function':{'name':'read_state','parameters':{'type':'object'}}}]),'local','First verse. Second verse. Third verse. End.'))
                assert poem['totalSeconds']>3 and poem['handover']['localAffinityAfter'] and poem['handover']['localFirstProgressSeconds']<3 and poem['handover']['localOutputTokens']==20 and len(cloud_calls)==count,poem
                messages += [msg('assistant','First verse. Second verse. Third verse. End.'),msg('user','pinned too slow')]
                start=time.monotonic()
                fallback=row(success(chat(messages),'cloud','cloud timeout fallback'))
                assert time.monotonic()-start>=2.5 and fallback['handover']['localAffinityBefore'] and fallback['handover']['localAffinityAfter']
                assert fallback['handover']['fallbackTrigger']=='first_content_timeout', fallback
                trace = fallback["handover"]
                local_trace, cloud_trace = trace["localTimeline"], trace["cloudTimeline"]
                assert 0 <= local_trace["start"] <= local_trace["queueStart"] <= local_trace["queueEnd"] <= local_trace["dispatch"], trace
                assert local_trace["dispatch"] < cloud_trace["start"] <= cloud_trace["dispatch"] <= cloud_trace["offer"], trace
                assert cloud_trace["offer"] <= trace["selectedAtSeconds"] <= fallback["totalSeconds"], trace
                # The cloud answer is canonical but affinity survives a slow local loser.
                messages += [msg('assistant','cloud timeout fallback'),msg('user','fresh local turn')]
                again=chat(messages)
                assert again[0]==200 and row(again[2])['handover']['mode']=='local_affinity'
                # One failed readiness probe must not cause a healthy pinned turn to race.
                fail_probe.set(); assert probe_failed.wait(6)
                count=len(cloud_calls)
                stable=messages+[msg('assistant',again[1]['message']['content']),msg('user','after failed probe')]
                probe_turn=row(success(chat(stable),'local','local result'))
                assert probe_turn['handover']['localAffinityBefore'] and len(cloud_calls)==count,probe_turn
                # Two completed invalid local answers, unlike valid slow losers, unpin.
                stable += [msg('assistant','local result'),msg('user','invalid local')]
                failure1=row(success(chat(stable),'cloud','Berlin'))
                assert failure1['handover']['localAffinityAfter'] and failure1['handover']['consecutiveLocalFailures']==1,failure1
                stable += [msg('assistant','Berlin'),msg('user','invalid local')]
                failure2=row(success(chat(stable),'cloud','Berlin'))
                assert not failure2['handover']['localAffinityAfter'] and failure2['handover']['consecutiveLocalFailures']==2 and failure2['handover']['affinityDecision']=='failure_limit',failure2
                # A separate source must not inherit affinity, even with identical text.
                other=chat(messages,source='another-client')
                assert other[0]==200 and not row(other[2])['handover']['localAffinityBefore']
                # Consent is per request, independent of affinity or scheduler priority.
                # This scenario is about privacy and readiness, not competing with a
                # detached speculative loser. Exercise the original zero-wait Instant
                # profile after all earlier work has released its admission leases.
                until(lambda: idle() and call('/gateway/queue')[1]['localModelReady'])
                count=len(cloud_calls)
                # A failed metadata probe must not make a local-only request race its
                # own forced warm-up when the underlying model is still ready.
                probe_failed.clear(); fail_probe.set(); assert probe_failed.wait(6)
                success(chat([msg('user','private marker')],headers={'X-Gateway-Privacy':'local-only'}),'local','local result')
                assert len(cloud_calls)==count
                assert any(x['messages'][-1]['content']=='private marker' for x in local_calls)
                # This is an independent two-provider race, not a QueueFirst turn.
                # Wait for the preceding private request's full admission cleanup.
                # The local mock holds a valid tool response until the cloud winner
                # has been delivered: no wall-clock race between mock responses.
                until(lambda: idle() and call('/gateway/queue')[1]['localModelReady'])
                tools=[{'type':'function','function':{'name':'turn_on','parameters':{'type':'object'}}}]
                try:
                    code,body,h=chat([msg('user','race tool')],tools=tools)
                    assert code==200 and h.get('X-Gateway-Route')=='cloud' and not body['message'].get('tool_calls'), (code,body,dict(h),call('/gateway/queue')[1])
                    assert body['message']['content']=='no tool needed',body
                    assert race_tool_started.is_set(), 'local candidate was never dispatched'
                    assert any(x['messages'][-1]['content']=='race tool' for x in cloud_calls)
                finally:
                    race_tool_release.set()
                until(idle)
                # Ensure the independently completed local tool candidate was
                # discarded rather than committed to the accepted conversation.
                until(lambda: row(h)['handover']['localOutcome']!='background_warming')
                tool_race=row(h)
                assert tool_race['route']=='cloud' and tool_race['handover']['localAttempted'] and tool_race['handover']['cloudAttempted'],tool_race
                assert tool_race['handover']['localOutcome']=='discarded_valid',tool_race
                assert tool_race['handover']['localPreparedAfter'] and not tool_race['handover']['localAffinityAfter'],tool_race
                count=len(cloud_calls)
                prepared=row(success(chat([msg('user','race tool'),msg('assistant','no tool needed'),msg('user','prepared continuation')],tools=tools),'local','local result'))
                assert prepared['conversationId']==tool_race['conversationId'] and prepared['handover']['localPreparedBefore'],prepared
                assert prepared['handover']['localAffinityAfter'] and len(cloud_calls)==count,prepared
                until(idle)
                # First actual text after the cloud winner is a cache hint, not
                # an accepted answer. The unused long generation must stop early.
                try:
                    prefix_headers=success(chat([msg('user','prefix probe')],tools=tools),'cloud','canonical prefix')
                    assert prefix_started.is_set() and not prefix_finish.is_set()
                    prefix_release.set()
                    until(lambda:row(prefix_headers)['handover']['localOutcome']!='background_warming')
                    hint=row(prefix_headers)
                    assert hint['handover']['localCancellationReason']=='prefix_prepared' and hint['handover']['localPreparedAfter'] and not hint['handover']['localAffinityAfter'],hint
                    assert not prefix_finish.is_set()
                finally: prefix_release.set(); prefix_finish.set()
                until(idle)
                count=len(cloud_calls)
                hint_turn=row(success(chat([msg('user','prefix probe'),msg('assistant','canonical prefix'),msg('user','after prepared prefix')],tools=tools),'local','local result'))
                assert hint_turn['handover']['localPreparedBefore'] and len(cloud_calls)==count,hint_turn
                until(idle)
                # Invalid local response cannot win even if it is faster.
                success(chat([msg('user','invalid local')]),'cloud','Berlin')
                # Native text streaming must deliver the first useful frame without
                # waiting for the terminal frame. The cloud loser is never exposed.
                until(lambda: idle() and call('/gateway/queue')[1]['localModelReady'])
                req=request('/api/chat',{'model':'gateway-instant:latest','messages':[msg('user','stream winner')],'stream':True})
                with urllib.request.urlopen(req,timeout=10) as res:
                    assert res.headers['X-Gateway-Route']=='local'
                    assert stream_first.is_set() and not stream_finish.is_set()
                    assert json.loads(res.readline())['message']['content']=='first '
                    stream_finish.set()
                    assert json.loads(res.readline())['message']['content']=='last'
                    assert not res.read()
                until(idle)
                # A compatible continuation on the same connection must not
                # cancel useful preparation. Unrelated or private work can still
                # preempt it; both paths keep the accepted cloud answer authoritative.
                conn=http.client.HTTPConnection(url.removeprefix('http://'),timeout=6)
                def on_same_connection(messages):
                    conn.request('POST','/api/chat',json.dumps({'model':'gateway-instant:latest','messages':messages,'stream':False}),{'Content-Type':'application/json','X-Gateway-Source':'handover'})
                    response=conn.getresponse(); return response.status,json.loads(response.read()),response.headers
                try:
                    start=time.monotonic()
                    preempt_headers=success(on_same_connection([msg('user','background preempt')]),'cloud','Berlin')
                    assert time.monotonic()-start<3 and preempt_started.is_set() and not preempt_finish.is_set()
                    messages=[msg('user','background preempt'),msg('assistant','Berlin'),msg('user','new foreground')]
                    successor=on_same_connection(messages)
                    assert successor[0]==200 and time.monotonic()-start<6,successor
                    assert row(preempt_headers)['handover']['localOutcome']=='background_warming',row(preempt_headers)
                    preempt_finish.set(); until(idle)
                    until(lambda:row(preempt_headers)['handover']['localOutcome']!='background_warming')
                    preserved=row(preempt_headers)
                    assert preserved['handover']['localOutcome']=='discarded_valid' and preserved['handover']['localCancellationReason'] is None,preserved
                    count=len(cloud_calls)
                    next_turn=row(success(on_same_connection(messages+[msg('assistant',successor[1]['message']['content']),msg('user','after compatible preparation')]),'local','local result'))
                    assert next_turn['handover']['mode'] in ('resident_local_first','prepared_local_first','local_affinity') and len(cloud_calls)==count,next_turn
                    until(idle)
                finally: conn.close(); preempt_finish.set()
                preempt_started.clear(); preempt_finish.clear()
                preempt_headers=success(chat([msg('user','background preempt')],source='interruptible-prep'),'cloud','Berlin')
                assert preempt_started.is_set()
                count=len(cloud_calls)
                success(chat([msg('user','private marker')],source='unrelated',model='gateway-private-interactive:latest'),'local','local result')
                assert len(cloud_calls)==count
                until(lambda:row(preempt_headers)['handover']['localOutcome']!='background_warming')
                preempted=row(preempt_headers)
                timed = preempted['handover']['localTimeline']
                assert timed['start'] <= timed['cancel'] <= timed['end'], preempted
                assert preempted['handover']['localOutcome']=='cancelled' and preempted['handover']['localCancellationReason']=='new_inference',preempted
                preempt_finish.set(); until(idle)
                # OpenAI-compatible SSE and exact-prefix affinity use the same
                # selection path without mixing native and OpenAI conversations.
                openai_messages=[msg('user','openai stream winner')]
                req=request('/v1/chat/completions',{'model':'gateway-instant:latest','messages':openai_messages,'stream':True})
                with urllib.request.urlopen(req,timeout=10) as res:
                    assert res.headers['X-Gateway-Route']=='local' and b'openai local' in res.read()
                until(idle)
                count=len(cloud_calls)
                code,body,h=call('/v1/chat/completions',{'model':'gateway-instant:latest','messages':openai_messages+[msg('assistant','openai local'),msg('user','openai pinned')],'stream':False})
                assert code==200 and h['X-Gateway-Route']=='local' and body['choices'][0]['message']['content']=='openai local'
                assert row(h)['handover']['localAffinityBefore'] and len(cloud_calls)==count
                # Reachability loss: cloud responds while a separate warm-up recovers.
                warm_started.clear(); allow_warm.clear()
                success(chat([msg('user','local unavailable')]),'cloud','cloud recovery')
                assert warm_started.wait(8)
                allow_warm.set()
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                # Reset the router through ordinary settings management. A lower
                # incidental resident context must not replace the learned value.
                def settings_change(**updates):
                    def apply():
                        current=call('/gateway/manage/settings',headers=admin)[1]
                        doc={'revision':current['revision'],'settings':current['settings']}
                        doc['settings'].update(updates)
                        status,body,_=call('/gateway/manage/settings',doc,admin,'PUT')
                        if status==409 and body.get('error')=='Gateway busy; retry when idle.': return False
                        assert status==200,(status,body)
                        return True
                    until(apply)
                settings_change(preemptBufferedForInstant=True)
                resident_context=4096
                until(lambda:call('/gateway/status')[1]['runnerContext']['loadedContext']==4096)
                state=call('/gateway/status')[1]['runnerContext']
                assert state['requestedContext'] is None and state['effectiveContext']==16384 and state['contextSource']=='learned' and not state['contextVerified'],state
                warm_started.clear(); allow_warm.clear()
                before_loads=len(warm_contexts)
                cold=row(success(chat([msg('user','restore learned context')]),'cloud','Berlin'))
                assert cold.get('localReadyWaitSeconds') is None,cold
                assert warm_started.wait(5) and type(warm_contexts[-1]) is int and warm_contexts[-1]==16384,warm_contexts
                allow_warm.set()
                until(lambda:call('/gateway/status')[1]['runnerContext']['contextVerified'] and idle())
                assert len(warm_contexts)==before_loads+1,warm_contexts
                # Reliable external utilization remains authoritative during
                # detached preparation, even under exclusive management.
                settings_change(preemptBufferedForInstant=False,desktopProtectionEnabled=True,exclusiveOllamaModelManagement=True,desktopRecoverySeconds=0)
                def gpu(external,managed=0):
                    code,body,_=call('/gateway/agent/gpu-attribution',{'reliable':True,'externalPercent':external,'managedOllamaPercent':managed},agent)
                    assert code==200,(code,body)
                gpu(0)
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                preempt_started.clear(); preempt_finish.clear()
                try:
                    game_headers=success(chat([msg('user','background preempt')],source='gaming-test'),'cloud','Berlin')
                    assert preempt_started.is_set()
                    gpu(95)
                    until(lambda:row(game_headers)['handover']['localOutcome']!='background_warming')
                    game=row(game_headers)
                    assert game['handover']['localOutcome']=='cancelled' and game['handover']['localCancellationReason']=='external_gpu_activity',game
                    assert call('/gateway/status')[1]['desktopProtection']['blockLocal']
                    count=len(local_calls)
                    success(chat([msg('user','game active')]),'cloud','Berlin')
                    assert len(local_calls)==count
                finally: preempt_finish.set(); gpu(0)
                until(idle)
                settings_change(desktopProtectionEnabled=False,exclusiveOllamaModelManagement=False)
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                # A known budget restriction cannot be bypassed by speculative routing.
                current=call('/gateway/manage/settings',headers=admin)[1]
                # GET includes read-only configuredKeys; PUT accepts only revision/settings.
                doc={'revision':current['revision'],'settings':current['settings']}
                doc['settings']['cloudDailyBudgetCents']=1
                def apply_budget():
                    status,body,_=call('/gateway/manage/settings',doc,admin,'PUT')
                    if status==409 and body.get('error')=='Gateway busy; retry when idle.':
                        return False
                    assert status==200, (status,body)
                    assert body['revision']==doc['revision']+1, body
                    assert body['settings']['cloudDailyBudgetCents']==1, body
                    return True
                until(apply_budget)
                # A successful settings change replaces the router and starts its poller.
                until(lambda:call('/gateway/queue')[1]['localModelReady'] and idle())
                count=len(cloud_calls)
                success(chat([msg('user','local only because budget')]),'local','local result')
                assert len(cloud_calls)==count
                print('Speculative HTTP routing, accepted history, affinity, timeout, privacy, streaming, recovery and budget tests passed.')
            except BaseException:
                log.seek(0); print(log.read(),file=sys.stderr)
                print('Recent mock HTTP exchanges (metadata only):', list(wire_log), file=sys.stderr)
                raise
            finally:
                allow_warm.set(); stream_finish.set(); preempt_finish.set(); race_tool_release.set(); prefix_release.set(); prefix_finish.set(); proc.terminate()
                try: proc.wait(timeout=5)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()
                for server in servers: server.shutdown(); server.server_close()

if __name__=='__main__': main()
